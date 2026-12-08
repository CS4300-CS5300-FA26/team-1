"""Generated templates, swapping exercises, and the plan's movement pools (ADR-023)."""

import random
from decimal import Decimal
from unittest import mock

from django.test import SimpleTestCase
from django.urls import reverse

from . import services
from .exercise_data import EQUIPMENT_FIXES, entries, equipment_class, equipment_of, is_mobility
from .models import Exercise, ExerciseSet, TemplateExercise, WorkoutTemplate
from .movements import POOLS, everything, options
from .test_services import catalog, log_workout
from .tests import WorkoutTestBase


class MovementPoolTests(SimpleTestCase):
    def test_every_pooled_id_is_in_the_catalog_and_not_a_stretch(self):
        for movement, pool in POOLS.items():
            for _, source_id in pool:
                with self.subTest(movement=movement, id=source_id):
                    self.assertIn(source_id, entries())
                    self.assertFalse(is_mobility(entries()[source_id]))

    def test_every_movement_has_a_bodyweight_option(self):
        for movement, pool in POOLS.items():
            self.assertIn('none', {required for required, _ in pool}, movement)

    def test_bodyweight_options_really_need_no_equipment(self):
        # PR review: the dataset lists some exercises as "body weight" whose steps need a dumbbell or a machine.
        for movement, pool in POOLS.items():
            for required, source_id in pool:
                if required == 'none':
                    with self.subTest(movement=movement, id=source_id):
                        self.assertEqual(equipment_of(entries()[source_id]), 'body weight')

    def test_mislabelled_bodyweight_entries_are_corrected(self):
        for source_id in EQUIPMENT_FIXES:
            with self.subTest(id=source_id):
                self.assertEqual(entries()[source_id]['equipment'], 'body weight')
                self.assertNotEqual(equipment_class(equipment_of(entries()[source_id])), 'none')

    def test_no_conventional_deadlift_in_the_plan(self):
        # PR review: endurance plans give every lift 15-20 reps, which doesn't suit a conventional deadlift.
        pooled = {entries()[source_id]['name'] for pool in POOLS.values() for _, source_id in pool}
        self.assertFalse({'barbell deadlift', 'trap bar deadlift', 'barbell sumo deadlift'} & pooled)

    def test_an_exercise_is_in_one_pool_only(self):
        ids = [source_id for pool in POOLS.values() for _, source_id in pool]
        self.assertEqual(len(ids), len(set(ids)))

    def test_equipment_users_get_equipment_options_and_others_get_bodyweight(self):
        dumbbell = {name for _, name in options('push', ['dumbbells'])}
        self.assertEqual(dumbbell, {'Dumbbell Bench Press', 'Dumbbell Incline Bench Press'})
        self.assertIn('Push-Up', {name for _, name in options('push', ['none'])})
        self.assertIn('Push-Up', {name for _, name in options('push', ['trampoline'])})

    def test_core_keeps_its_bodyweight_options_alongside_equipment(self):
        core = {name for _, name in options('core', ['machines'])}
        self.assertTrue({'Cable Kneeling Crunch', 'Front Plank with Twist', 'Dead Bug'} <= core)

    def test_everything_offers_what_options_offers_and_no_more(self):
        for equipment in (['dumbbells'], ['none'], ['barbell', 'machines', 'cardio'], []):
            with self.subTest(equipment=equipment):
                expected = {name for movement in POOLS for _, name in options(movement, equipment)}
                self.assertEqual(set(everything(equipment)), expected)
        self.assertNotIn('Push-Up', everything(['dumbbells']))


class GenerateTemplateServiceTests(WorkoutTestBase):
    def generate(self, targets=('pectorals', 'lats'), equipment=('dumbbells', 'machines'), count=6, seed=1):
        return services.generate_template(
            self.user, 'Generated', list(targets), list(equipment), count, 3, 10, rng=random.Random(seed)
        )

    def test_it_builds_the_size_asked_for_from_the_chosen_muscles_and_equipment(self):
        template, count, _ = self.generate()
        items = list(template.items.select_related('exercise'))
        self.assertEqual(count, 6)
        self.assertEqual(len(items), 6)
        self.assertEqual(template.owner, self.user)
        for item in items:
            self.assertIn(item.exercise.target, {'pectorals', 'lats'})
            self.assertIn(item.exercise.equipment, {'dumbbells', 'machines'})
            self.assertIsNone(item.exercise.owner_id)
            self.assertFalse(item.exercise.is_mobility)

    def test_muscles_take_turns(self):
        template, _, _ = self.generate()
        targets = [item.exercise.target for item in template.items.select_related('exercise')]
        self.assertEqual(targets, ['pectorals', 'lats'] * 3)

    def test_hand_picked_exercises_come_first(self):
        template, _, _ = self.generate(count=4)
        curated = services._curated_ids()
        self.assertTrue(all(item.exercise.source_id in curated for item in template.items.select_related('exercise')))

    def test_different_runs_give_different_workouts(self):
        workouts = {
            tuple(item.exercise_id for item in self.generate(seed=seed).template.items.all()) for seed in range(5)
        }
        self.assertGreater(len(workouts), 1)

    def test_timed_exercises_get_seconds_and_the_rest_get_reps(self):
        template, _, _ = self.generate(targets=['abs'], equipment=['none'], count=10)
        for item in template.items.select_related('exercise'):
            expected = services.DEFAULT_TARGET_SECONDS if item.exercise.tracking == 'time' else 10
            self.assertEqual(item.target_reps, expected, item.exercise.name)

    def test_steady_cardio_is_one_set_of_the_chosen_minutes_and_intervals_are_short_sets(self):
        template, _, _ = services.generate_template(
            self.user,
            'Cardio',
            ['cardiovascular system'],
            ['none', 'cardio'],
            10,
            3,
            10,
            cardio_minutes=25,
            rng=random.Random(3),
        )
        targets = {item.exercise.name: (item.target_sets, item.target_reps) for item in template.items.all()}
        self.assertIn('Run', targets)  # hand-picked, so always among the first
        self.assertEqual(targets['Run'], (1, 25 * 60))
        intervals = [t for name, t in targets.items() if not services.is_steady_cardio(catalog(name))]
        self.assertTrue(intervals)
        self.assertTrue(all(t == (3, services.DEFAULT_TARGET_SECONDS) for t in intervals))

    def test_fewer_matches_than_asked_gives_what_there_is(self):
        _, count, _ = self.generate(targets=['abductors'], equipment=['none'], count=10)
        self.assertLess(count, 10)

    def test_muscles_with_nothing_for_the_equipment_are_reported(self):
        generated = self.generate(targets=['pectorals', 'abductors'], equipment=['cardio', 'dumbbells'], count=4)
        self.assertEqual(generated.missing, ['abductors'])
        self.assertTrue(all(item.exercise.target == 'pectorals' for item in generated.template.items.all()))

    def test_no_matches_is_an_error_and_creates_nothing(self):
        with self.assertRaises(services.WorkoutError):
            self.generate(targets=['abductors'], equipment=['cardio'])
        self.assertFalse(WorkoutTemplate.objects.filter(owner=self.user).exists())

    def test_the_template_cap_applies(self):
        for number in range(services.MAX_TEMPLATES):
            WorkoutTemplate.objects.create(owner=self.user, name=f'T{number}')
        with self.assertRaises(services.WorkoutError):
            self.generate()

    def test_a_name_already_used_gets_a_number(self):
        first, _, _ = self.generate()
        second, _, _ = self.generate()
        self.assertEqual((first.name, second.name), ('Generated', 'Generated (2)'))


class GenerateTemplatePageTests(WorkoutTestBase):
    url = reverse('workout_template_generate')

    def test_login_required(self):
        self.client.logout()
        self.assertRedirects(self.client.get(self.url), f'{reverse("login")}?next={self.url}')

    def test_the_form_starts_from_the_profiles_equipment(self):
        page = self.client.get(self.url)
        self.assertEqual(sorted(page.context['form'].initial['equipment']), ['barbell', 'dumbbells', 'none'])
        self.assertContains(page, 'Pectorals')
        self.assertContains(page, '<h1>Generate a template</h1>', html=True)

    def test_posting_creates_a_template_and_opens_it(self):
        data = {'name': 'Chest and back', 'targets': ['pectorals', 'upper back'], 'equipment': ['barbell']}
        response = self.client.post(self.url, {**data, 'count': 4, 'sets': 4, 'reps': 8, 'cardio_minutes': 20})
        template = WorkoutTemplate.objects.get(owner=self.user)
        self.assertRedirects(response, reverse('workout_template', args=[template.pk]))
        self.assertEqual(template.items.count(), 4)
        self.assertEqual({item.target_sets for item in template.items.all()}, {4})

    def test_bad_choices_are_refused_with_messages(self):
        response = self.client.post(self.url, {'name': '', 'targets': ['gills'], 'equipment': [], 'count': 50})
        self.assertEqual(response.status_code, 200)
        form = response.context['form']
        self.assertEqual(set(form.errors), {'name', 'targets', 'equipment', 'count', 'sets', 'reps', 'cardio_minutes'})
        self.assertFalse(WorkoutTemplate.objects.filter(owner=self.user).exists())

    def test_more_muscles_than_exercises_is_refused(self):
        # PR review: with 8 muscles and 3 exercises, the last 5 muscles were silently left out.
        targets = ['pectorals', 'lats', 'quads', 'glutes', 'biceps', 'triceps', 'delts', 'abs']
        data = {'name': 'Everything', 'targets': targets, 'equipment': ['dumbbells'], 'count': 3, 'sets': 3}
        response = self.client.post(self.url, {**data, 'reps': 10, 'cardio_minutes': 20})
        self.assertContains(response, 'You picked 8 muscles but only 3 exercises')
        self.assertFalse(WorkoutTemplate.objects.filter(owner=self.user).exists())

    def test_the_message_names_muscles_that_got_nothing(self):
        data = {'name': 'Mixed', 'targets': ['pectorals', 'abductors'], 'equipment': ['dumbbells'], 'count': 4}
        response = self.client.post(self.url, {**data, 'sets': 3, 'reps': 10, 'cardio_minutes': 20}, follow=True)
        self.assertContains(response, 'Nothing for abductors with that equipment')

    def test_no_matches_is_shown_on_the_form(self):
        data = {'name': 'Hips', 'targets': ['abductors'], 'equipment': ['cardio'], 'count': 3}
        response = self.client.post(self.url, {**data, 'sets': 3, 'reps': 10, 'cardio_minutes': 20})
        self.assertContains(response, 'No exercises match those muscles')


class CorrectedEquipmentTests(WorkoutTestBase):
    def test_cardio_machines_count_as_cardio_equipment(self):
        # PR review: the incline treadmill and two bikes are "leverage machine" in the dataset.
        for source_id in ('3666', '0798', '2331'):
            self.assertEqual(Exercise.objects.get(source_id=source_id).equipment, 'cardio')
        self.assertEqual(Exercise.objects.get(source_id='0577').equipment, 'machines')  # a chest press stays a machine
        template, _, _ = services.generate_template(
            self.user, 'Cardio', ['cardiovascular system'], ['cardio'], 10, 3, 10, rng=random.Random(1)
        )
        names = {item.exercise.name for item in template.items.select_related('exercise')}
        self.assertIn('Walking on Incline Treadmill', names)

    def test_corrected_entries_are_stored_with_their_real_equipment(self):
        curl = Exercise.objects.get(source_id='1770')
        self.assertEqual(
            (curl.equipment, curl.equipment_detail, curl.tracking), ('dumbbells', 'dumbbell', 'weight_reps')
        )
        self.assertEqual(Exercise.objects.get(source_id='3193').equipment, 'machines')

    def test_no_equipment_templates_never_get_them(self):
        for seed in range(5):
            template, _, _ = services.generate_template(
                self.user,
                f'Home {seed}',
                ['biceps', 'upper back', 'hamstrings'],
                ['none'],
                10,
                3,
                10,
                rng=random.Random(seed),
            )
            ids = {item.exercise.source_id for item in template.items.select_related('exercise')}
            self.assertFalse(ids & set(EQUIPMENT_FIXES), seed)


class CardioDefaultsTests(WorkoutTestBase):
    def test_adding_steady_cardio_by_hand_starts_at_one_long_set(self):
        template = WorkoutTemplate.objects.create(owner=self.user, name='Mine')
        item = services.add_template_item(template, catalog('Walking on Incline Treadmill'))
        self.assertEqual((item.target_sets, item.target_reps), (1, services.DEFAULT_CARDIO_MINUTES * 60))
        session, _ = self.start()
        entry = services.add_exercise(session, catalog('Run'))
        self.assertEqual([s.seconds for s in entry.sets.all()], [services.DEFAULT_CARDIO_MINUTES * 60])

    def test_your_own_timed_cardio_starts_as_one_long_set(self):
        # PR review: a custom "Swimming" got 3 x 30 seconds.
        swim = Exercise.objects.create(owner=self.user, name='Swimming', category='cardio', tracking='time')
        template = WorkoutTemplate.objects.create(owner=self.user, name='Mine')
        item = services.add_template_item(template, swim)
        self.assertEqual((item.target_sets, item.target_reps), (1, services.DEFAULT_CARDIO_MINUTES * 60))
        session, _ = self.start()
        entry = services.add_exercise(session, swim)
        self.assertEqual([s.seconds for s in entry.sets.all()], [services.DEFAULT_CARDIO_MINUTES * 60])
        plank = services.add_template_item(template, catalog('Power Point Plank'))
        services.swap_template_item(plank, swim)
        self.assertEqual((plank.target_sets, plank.target_reps), (1, services.DEFAULT_CARDIO_MINUTES * 60))

    def test_your_own_untimed_or_non_cardio_exercises_keep_the_usual_defaults(self):
        jacks = Exercise.objects.create(owner=self.user, name='Star Jumps', category='cardio', tracking='reps')
        hold = Exercise.objects.create(owner=self.user, name='Wall Sit', category='legs', tracking='time')
        template = WorkoutTemplate.objects.create(owner=self.user, name='Mine')
        self.assertEqual(services.add_template_item(template, jacks).target_reps, services.DEFAULT_TARGET_REPS)
        item = services.add_template_item(template, hold)
        self.assertEqual((item.target_sets, item.target_reps), (3, services.DEFAULT_TARGET_SECONDS))
        self.assertFalse(services.is_steady_cardio(catalog('Burpee')))

    def test_a_set_added_after_deleting_them_all_keeps_the_cardio_default(self):
        # PR review: with no set left to copy, Add set gave a run 30 seconds.
        session, _ = self.start()
        entry = services.add_exercise(session, catalog('Run'))
        entry.sets.all().delete()
        self.assertEqual(services.add_set(entry).seconds, services.DEFAULT_CARDIO_MINUTES * 60)
        plank = services.add_exercise(session, catalog('Power Point Plank'))
        plank.sets.all().delete()
        self.assertEqual(services.add_set(plank).seconds, services.DEFAULT_TARGET_SECONDS)

    def test_swapping_a_lift_for_steady_cardio_resets_the_target_to_minutes(self):
        template = WorkoutTemplate.objects.create(owner=self.user, name='Mine')
        item = services.add_template_item(template, catalog('Push-Up'))
        services.swap_template_item(item, catalog('Run'))
        self.assertEqual((item.target_sets, item.target_reps), (1, services.DEFAULT_CARDIO_MINUTES * 60))

    def test_swapping_between_steady_cardio_and_other_timed_moves_resets_the_target(self):
        # PR review: both are timed, but a 20-minute run isn't a 1,200-second plank, nor a 30-second plank a run.
        template = WorkoutTemplate.objects.create(owner=self.user, name='Mine')
        item = services.add_template_item(template, catalog('Run'))
        services.swap_template_item(item, catalog('Power Point Plank'))
        self.assertEqual((item.target_sets, item.target_reps), (3, services.DEFAULT_TARGET_SECONDS))
        services.swap_template_item(item, catalog('Walking on Incline Treadmill'))
        self.assertEqual((item.target_sets, item.target_reps), (1, services.DEFAULT_CARDIO_MINUTES * 60))

    def test_swapping_within_a_kind_keeps_the_users_target(self):
        template = WorkoutTemplate.objects.create(owner=self.user, name='Mine')
        item = services.add_template_item(template, catalog('Run'), target_reps=35 * 60)
        services.swap_template_item(item, catalog('Walking on Incline Treadmill'))
        self.assertEqual((item.target_sets, item.target_reps), (1, 35 * 60))
        plank = services.add_template_item(template, catalog('Power Point Plank'), target_sets=4, target_reps=60)
        services.swap_template_item(plank, catalog('Front Plank with Twist'))
        self.assertEqual((plank.target_sets, plank.target_reps), (4, 60))

    def test_swapping_a_workouts_run_for_a_plank_gives_plank_sets(self):
        session, _ = self.start()
        entry = services.add_exercise(session, catalog('Run'))
        services.swap_entry(entry, catalog('Power Point Plank'))
        self.assertEqual([s.seconds for s in entry.sets.all()], [services.DEFAULT_TARGET_SECONDS] * 3)
        services.swap_entry(entry, catalog('Run'))
        self.assertEqual([s.seconds for s in entry.sets.all()], [services.DEFAULT_CARDIO_MINUTES * 60])


class AlternativesTests(WorkoutTestBase):
    def test_same_muscle_with_the_same_equipment_first(self):
        bench = catalog('Barbell Bench Press')
        found = services.alternatives(self.user, bench)
        self.assertNotIn(bench, found)
        self.assertTrue(found)
        self.assertTrue(all(e.target == 'pectorals' and not e.is_mobility for e in found))
        self.assertEqual(found[0].equipment, 'barbell')
        self.assertLessEqual(len(found), services.MAX_ALTERNATIVES)

    def test_your_own_exercises_use_their_muscle_group(self):
        mine = Exercise.objects.create(owner=self.user, name='Sandbag Carry', category='full_body')
        other = Exercise.objects.create(owner=self.user, name='Sled Drag', category='full_body')
        theirs = Exercise.objects.create(owner=self.make_user('other'), name='Tire Flip', category='full_body')
        found = services.alternatives(self.user, mine)
        self.assertIn(other, found)
        self.assertNotIn(theirs, found)


class SwapTemplateItemTests(WorkoutTestBase):
    def setUp(self):
        super().setUp()
        self.template = WorkoutTemplate.objects.create(owner=self.user, name='Mine')
        self.item = TemplateExercise.objects.create(
            template=self.template, exercise=catalog('Barbell Bench Press'), target_sets=4, target_reps=8
        )
        self.url = reverse('workout_template_item_swap', args=[self.item.pk])

    def test_the_page_lists_alternatives_and_searches_the_library(self):
        page = self.client.get(self.url)
        self.assertContains(page, 'Swap Barbell Bench Press')
        self.assertContains(page, 'Dumbbell Bench Press')
        search = self.client.get(self.url, {'q': 'goblet'})
        self.assertContains(search, 'Dumbbell Goblet Squat')

    def test_swapping_keeps_the_targets(self):
        dumbbell = catalog('Dumbbell Bench Press')
        response = self.client.post(self.url, {'exercise': dumbbell.pk})
        self.assertRedirects(response, f'{reverse("workout_template", args=[self.template.pk])}#item-{self.item.pk}')
        self.item.refresh_from_db()
        self.assertEqual((self.item.exercise, self.item.target_sets, self.item.target_reps), (dumbbell, 4, 8))

    def test_swapping_to_a_timed_exercise_resets_the_target_to_seconds(self):
        self.client.post(self.url, {'exercise': catalog('Power Point Plank').pk})
        self.item.refresh_from_db()
        self.assertEqual(self.item.target_reps, services.DEFAULT_TARGET_SECONDS)

    def test_only_your_templates_and_visible_exercises(self):
        theirs = Exercise.objects.create(owner=self.make_user('other'), name='Secret Lift', category='chest')
        self.assertEqual(self.client.post(self.url, {'exercise': theirs.pk}).status_code, 404)
        self.assertRedirects(self.client.post(self.url, {'exercise': ''}), self.url)
        example = WorkoutTemplate.objects.get(owner__isnull=True, name='Push Day').items.all()[0]
        example_url = reverse('workout_template_item_swap', args=[example.pk])
        self.assertEqual(self.client.get(example_url).status_code, 404)
        self.assertEqual(self.client.post(example_url, {'exercise': catalog('Push-Up').pk}).status_code, 404)


class SwapEntryTests(WorkoutTestBase):
    def setUp(self):
        super().setUp()
        self.session, _ = self.start()
        self.entry = services.add_exercise(self.session, catalog('Barbell Bench Press'), target_sets=4, target_reps=8)
        self.url = reverse('workout_swap_exercise', args=[self.entry.pk])

    def test_swapping_rebuilds_the_sets_for_the_new_exercise(self):
        squat = catalog('Dumbbell Goblet Squat')
        log_workout(self.user, squat, [(Decimal('40'), 12, None, True)] * 2)
        self.client.post(self.url, {'exercise': squat.pk})
        self.entry.refresh_from_db()
        self.assertEqual(self.entry.exercise, squat)
        sets = list(self.entry.sets.all())
        self.assertEqual([(s.weight, s.reps, s.completed) for s in sets], [(Decimal('40'), 12, False)] * 2)

    def test_without_history_the_set_count_and_target_carry_over(self):
        self.client.post(self.url, {'exercise': catalog('Dumbbell Bench Press').pk})
        self.assertEqual([s.reps for s in self.entry.sets.all()], [8, 8, 8, 8])

    def test_the_session_page_offers_swap_until_a_set_is_done(self):
        page = self.client.get(reverse('workout_session', args=[self.session.pk]))
        self.assertContains(page, f'href="{self.url}"')
        self.assertContains(page, f'href="{reverse("exercise_detail", args=[self.entry.exercise_id])}"')
        first = self.entry.sets.first()
        first.completed = True
        first.save()
        page = self.client.get(reverse('workout_session', args=[self.session.pk]))
        self.assertNotContains(page, f'href="{self.url}"')

    def test_an_exercise_with_done_sets_cant_be_swapped(self):
        ExerciseSet.objects.filter(entry=self.entry).update(completed=True)
        self.client.post(self.url, {'exercise': catalog('Push-Up').pk})
        self.entry.refresh_from_db()
        self.assertEqual(self.entry.exercise.name, 'Barbell Bench Press')

    def test_a_finished_workout_cant_swap(self):
        with self.assertRaises(services.WorkoutError):
            self.session.finished_at = self.session.started_at
            self.session.save()
            services.swap_entry(self.entry, catalog('Push-Up'))

    def test_another_users_entry_is_not_found(self):
        self.client.force_login(self.make_user('other'))
        self.assertEqual(self.client.get(self.url).status_code, 404)
        self.assertEqual(self.client.post(self.url, {'exercise': catalog('Push-Up').pk}).status_code, 404)


class TemplatePickerTests(WorkoutTestBase):
    def test_adding_to_a_template_uses_the_searchable_picker(self):
        template = WorkoutTemplate.objects.create(owner=self.user, name='Mine')
        url = reverse('workout_template_add', args=[template.pk])
        detail = self.client.get(reverse('workout_template', args=[template.pk]))
        self.assertContains(detail, f'href="{url}"')
        page = self.client.get(url, {'q': 'goblet'})
        self.assertContains(page, 'Dumbbell Goblet Squat')
        self.assertContains(page, f'action="{url}"')
        other = WorkoutTemplate.objects.create(owner=self.make_user('other'), name='Theirs')
        self.assertEqual(self.client.get(reverse('workout_template_add', args=[other.pk])).status_code, 404)


class CreateFromTemplatePickerTests(WorkoutTestBase):
    """PR review: an exercise created from a template's picker is added to that template."""

    def setUp(self):
        super().setUp()
        self.template = WorkoutTemplate.objects.create(owner=self.user, name='Mine')
        self.create_url = f'{reverse("exercise_create")}?template={self.template.pk}'
        self.data = {'name': 'Sandbag Carry', 'category': 'full_body', 'equipment': 'none', 'tracking': 'time'}

    def test_the_picker_and_template_page_link_to_create_with_the_template(self):
        picker = self.client.get(reverse('workout_template_add', args=[self.template.pk]))
        self.assertContains(picker, f'href="{self.create_url}"')
        detail = self.client.get(reverse('workout_template', args=[self.template.pk]))
        self.assertContains(detail, f'href="{self.create_url}"')
        form = self.client.get(self.create_url)
        self.assertContains(form, 'added to your template Mine')
        self.assertContains(form, f'<input type="hidden" name="template" value="{self.template.pk}">', html=True)

    def test_creating_adds_it_to_the_template(self):
        response = self.client.post(reverse('exercise_create'), {**self.data, 'template': self.template.pk})
        self.assertRedirects(response, reverse('workout_template', args=[self.template.pk]))
        item = self.template.items.get()
        self.assertEqual((item.exercise.name, item.target_reps), ('Sandbag Carry', services.DEFAULT_TARGET_SECONDS))

    def test_another_users_template_is_ignored(self):
        theirs = WorkoutTemplate.objects.create(owner=self.make_user('other'), name='Theirs')
        response = self.client.post(reverse('exercise_create'), {**self.data, 'template': theirs.pk})
        self.assertRedirects(response, reverse('exercise_list'))
        self.assertFalse(theirs.items.exists())
        self.assertTrue(Exercise.objects.filter(owner=self.user, name='Sandbag Carry').exists())

    def test_a_full_template_still_keeps_the_new_exercise(self):
        with mock.patch.object(services, 'MAX_TEMPLATE_ITEMS', 0):
            response = self.client.post(reverse('exercise_create'), {**self.data, 'template': self.template.pk})
        self.assertRedirects(response, reverse('workout_template', args=[self.template.pk]))
        self.assertFalse(self.template.items.exists())
        self.assertTrue(Exercise.objects.filter(owner=self.user, name='Sandbag Carry').exists())


class RemoveSetDuringWorkoutTests(WorkoutTestBase):
    """Feedback: a workout in progress could only grow sets, so a 3-set prescription couldn't become 2."""

    def test_a_live_workout_offers_remove_on_each_set_and_it_works(self):
        session, _ = self.start()
        entry = services.add_exercise(session, catalog('Push-Up'), target_sets=3)
        page = self.client.get(reverse('workout_session', args=[session.pk]))
        last = entry.sets.last()
        self.assertContains(page, f'action="{reverse("workout_delete_set", args=[last.pk])}"')
        self.assertContains(page, 'aria-label="Remove set 3 of Push-Up"')
        self.client.post(reverse('workout_delete_set', args=[last.pk]))
        self.assertEqual(entry.sets.count(), 2)
