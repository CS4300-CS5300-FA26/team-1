"""Workout logging rules (story D-9): the catalog, history prefill, finishing, templates, and plan progress."""

import threading
from datetime import date, datetime, timedelta
from decimal import Decimal
from unittest import mock, skipUnless

from django.contrib.auth.models import User
from django.db import IntegrityError, connection, transaction
from django.test import TestCase, TransactionTestCase
from django.utils import timezone

from plans.generator import EXERCISES as PLAN_EXERCISES

from . import services
from .catalog import TEMPLATES, CatalogError, read_catalog, sync_catalog
from .exercise_data import entries
from .models import (
    MAX_ENTRIES_PER_SESSION,
    MAX_SETS_PER_ENTRY,
    MAX_TEMPLATE_SETS,
    MAX_TEMPLATES,
    Exercise,
    ExerciseSet,
    SessionExercise,
    WorkoutSession,
    WorkoutTemplate,
)
from .templatetags.workouts import duration, pounds, set_text, weight

PASSWORD = 'Lift-Heavy-2026!'


def make_user(username='lifter'):
    return User.objects.create_user(username, f'{username}@example.com', PASSWORD)


def catalog(name):
    return Exercise.objects.get(owner__isnull=True, is_active=True, name=name)


def log_workout(user, exercise, sets, started_at=None, finished=True, name='Workout'):
    """A workout with one exercise and the given (weight, reps, seconds, completed) sets."""
    started_at = started_at or timezone.now() - timedelta(hours=1)
    session = WorkoutSession.objects.create(
        user=user,
        name=name,
        started_at=started_at,
        finished_at=started_at + timedelta(minutes=45) if finished else None,
    )
    entry = SessionExercise.objects.create(session=session, exercise=exercise)
    for position, (w, reps, seconds, completed) in enumerate(sets):
        ExerciseSet.objects.create(
            entry=entry, position=position, weight=w, reps=reps, seconds=seconds, completed=completed
        )
    return session


class CatalogTests(TestCase):
    """The catalog comes from data/exercise_catalog.json (ADR-023); sync_catalog() has already run after migrate."""

    def test_every_exercise_the_plan_can_prescribe_is_in_the_catalog(self):
        names = {name for options in PLAN_EXERCISES.values() for _, name in options}
        in_catalog = set(Exercise.objects.filter(owner__isnull=True, is_active=True).values_list('name', flat=True))
        self.assertEqual(names - in_catalog, set())

    def test_every_entry_of_the_file_is_loaded_with_its_details(self):
        self.assertEqual(Exercise.objects.filter(owner__isnull=True, is_active=True).count(), len(entries()))
        squat = Exercise.objects.get(source_id='1760')
        self.assertEqual(squat.name, 'Dumbbell Goblet Squat')
        self.assertEqual(
            (squat.category, squat.equipment, squat.tracking, squat.target, squat.equipment_detail),
            ('legs', 'dumbbells', 'weight_reps', 'quads', 'dumbbell'),
        )
        self.assertTrue(squat.steps)
        self.assertEqual(Exercise.objects.get(source_id='3665').tracking, 'time')  # power point plank
        self.assertEqual(Exercise.objects.get(source_id='0662').tracking, 'reps')  # push-up
        self.assertTrue(Exercise.objects.get(source_id='1511').is_mobility)  # hamstring stretch

    def test_the_example_templates_with_their_exercises(self):
        examples = WorkoutTemplate.objects.filter(owner__isnull=True)
        self.assertEqual(sorted(t.name for t in examples), sorted(name for name, _, _ in TEMPLATES))
        push = examples.get(name='Push Day')
        self.assertEqual([item.exercise.name for item in push.items.all()][0], 'Barbell Bench Press')
        self.assertEqual(push.items.count(), len(TEMPLATES[0][2]))

    def test_sync_is_idempotent(self):
        sync_catalog()
        sync_catalog()
        self.assertEqual(Exercise.objects.filter(owner__isnull=True).count(), len(entries()))
        self.assertEqual(WorkoutTemplate.objects.filter(owner__isnull=True).count(), len(TEMPLATES))

    def test_rows_that_leave_the_file_are_retired_not_deleted(self):
        user = make_user()
        bench = catalog('Barbell Front Squat')  # in no example template
        log_workout(user, bench, [(Decimal('135'), 5, None, True)])
        data = read_catalog()
        data['exercises'] = [e for e in data['exercises'] if e['id'] != bench.source_id]
        with mock.patch('workouts.catalog.read_catalog', return_value=data):
            result = sync_catalog()
        bench.refresh_from_db()
        self.assertFalse(bench.is_active)
        self.assertEqual(result.deactivated, 1)
        self.assertNotIn(bench, Exercise.objects.visible_to(user))
        self.assertEqual(SessionExercise.objects.get(session__user=user).exercise, bench)
        sync_catalog()  # back in the file: active again
        bench.refresh_from_db()
        self.assertTrue(bench.is_active)

    def test_an_old_built_in_with_a_catalog_name_is_adopted_so_history_carries_over(self):
        user = make_user()
        old_squat = Exercise.objects.create(owner=None, name='Leg Press Machine Thing', category='legs')
        old_bench = Exercise.objects.create(owner=None, name='Barbell Bench Press', category='chest')
        Exercise.objects.filter(source_id='0025').delete()  # as if the catalog had never been loaded
        log_workout(user, old_bench, [(Decimal('135'), 5, None, True)])
        sync_catalog()
        old_bench.refresh_from_db()
        old_squat.refresh_from_db()
        self.assertEqual((old_bench.source_id, old_bench.is_active, old_bench.target), ('0025', True, 'pectorals'))
        self.assertFalse(old_squat.is_active)
        self.assertEqual(services.last_performance(user, catalog('Barbell Bench Press'))[0].reps, 5)

    def test_a_bad_file_changes_nothing(self):
        before = Exercise.objects.filter(owner__isnull=True).count()
        broken = {'exercises': [{**read_catalog()['exercises'][0], 'steps': []}]}
        with mock.patch('workouts.catalog.read_catalog', return_value=broken), self.assertRaises(CatalogError):
            sync_catalog()
        self.assertEqual(Exercise.objects.filter(owner__isnull=True, is_active=True).count(), before)

    def test_names_are_unique_per_owner_ignoring_case(self):
        user = make_user()
        Exercise.objects.create(owner=user, name='Sled Push', category='legs')
        with self.assertRaises(IntegrityError), transaction.atomic():
            Exercise.objects.create(owner=user, name='sled push', category='legs')
        # Another user may use the same name.
        Exercise.objects.create(owner=make_user('other'), name='Sled Push', category='legs')

    def test_catalog_ids_are_unique(self):
        with self.assertRaises(IntegrityError), transaction.atomic():
            Exercise.objects.create(owner=None, name='Copy', category='core', source_id='0662')

    def test_visible_to_returns_built_ins_and_own_rows_only(self):
        alice, bob = make_user('alice'), make_user('bob')
        mine = Exercise.objects.create(owner=alice, name='Alice Move', category='core')
        theirs = Exercise.objects.create(owner=bob, name='Bob Move', category='core')
        visible = Exercise.objects.visible_to(alice)
        self.assertIn(mine, visible)
        self.assertNotIn(theirs, visible)
        self.assertIn(catalog('Power Point Plank'), visible)


class SessionRuleTests(TestCase):
    def setUp(self):
        self.user = make_user()

    def test_only_one_workout_in_progress_per_user(self):
        WorkoutSession.objects.create(user=self.user, name='A')
        with self.assertRaises(IntegrityError), transaction.atomic():
            WorkoutSession.objects.create(user=self.user, name='B')

    def test_start_returns_the_workout_already_in_progress(self):
        first, created = services.start_session(self.user, 'A')
        again, created_again = services.start_session(self.user, 'B')
        self.assertTrue(created)
        self.assertFalse(created_again)
        self.assertEqual(first, again)

    def test_template_fills_the_session_with_empty_sets_at_its_targets(self):
        template = WorkoutTemplate.objects.get(name='Leg Day')
        session, _ = services.start_session(self.user, template.name, template=template)
        entries = list(session.entries.all())
        self.assertEqual([e.exercise.source_id for e in entries], [item[0] for item in TEMPLATES[2][2]])
        squat = entries[0]
        self.assertEqual(squat.sets.count(), 4)
        self.assertTrue(all(s.reps == 8 and s.weight is None and not s.completed for s in squat.sets.all()))
        plank = entries[-1]
        self.assertEqual([s.seconds for s in plank.sets.all()], [45, 45, 45])

    def test_last_weights_and_reps_carry_over_until_changed(self):
        bench = catalog('Barbell Bench Press')
        log_workout(self.user, bench, [(Decimal('135'), 8, None, True), (Decimal('135'), 7, None, True)])
        session, _ = services.start_session(self.user, 'Push')
        entry = services.add_exercise(session, bench)
        self.assertEqual(
            [(s.weight, s.reps, s.completed) for s in entry.sets.all()],
            [(Decimal('135.00'), 8, False), (Decimal('135.00'), 7, False)],
        )

    def test_prefill_uses_the_most_recent_workout_and_only_done_sets(self):
        bench = catalog('Barbell Bench Press')
        log_workout(self.user, bench, [(Decimal('95'), 10, None, True)], started_at=timezone.now() - timedelta(days=9))
        log_workout(
            self.user,
            bench,
            [(Decimal('115'), 8, None, True), (Decimal('200'), 1, None, False)],
            started_at=timezone.now() - timedelta(days=2),
        )
        session, _ = services.start_session(self.user, 'Push')
        entry = services.add_exercise(session, bench)
        self.assertEqual([(s.weight, s.reps) for s in entry.sets.all()], [(Decimal('115.00'), 8)])

    def test_another_users_history_is_never_used(self):
        bench = catalog('Barbell Bench Press')
        log_workout(make_user('other'), bench, [(Decimal('315'), 5, None, True)])
        session, _ = services.start_session(self.user, 'Push')
        entry = services.add_exercise(session, bench)
        self.assertTrue(all(s.weight is None for s in entry.sets.all()))

    def test_finish_keeps_done_sets_only_and_drops_empty_exercises(self):
        session, _ = services.start_session(self.user, 'Mixed')
        bench = services.add_exercise(session, catalog('Barbell Bench Press'))
        services.add_exercise(session, catalog('Power Point Plank'))
        first = bench.sets.first()
        first.weight, first.completed = Decimal('100'), True
        first.save()

        summary = services.finish_session(session)

        session.refresh_from_db()
        self.assertIsNotNone(session.finished_at)
        self.assertEqual(list(session.entries.values_list('exercise__name', flat=True)), ['Barbell Bench Press'])
        self.assertEqual(ExerciseSet.objects.filter(entry__session=session).count(), 1)
        self.assertEqual((summary.exercises, summary.sets, summary.volume), (1, 1, Decimal('1000')))

    def test_finish_needs_a_done_set(self):
        session, _ = services.start_session(self.user, 'Empty')
        services.add_exercise(session, catalog('Push-Up'))
        with self.assertRaises(services.WorkoutError):
            services.finish_session(session)
        session.refresh_from_db()
        self.assertTrue(session.is_active)

    def test_caps_on_exercises_and_sets(self):
        session, _ = services.start_session(self.user, 'Big')
        push_up = catalog('Push-Up')
        for _ in range(MAX_ENTRIES_PER_SESSION):
            entry = services.add_exercise(session, push_up)
        with self.assertRaises(services.WorkoutError):
            services.add_exercise(session, push_up)
        while entry.sets.count() < MAX_SETS_PER_ENTRY:
            services.add_set(entry)
        with self.assertRaises(services.WorkoutError):
            services.add_set(entry)

    def test_added_set_repeats_the_last_one(self):
        session, _ = services.start_session(self.user, 'Push')
        entry = services.add_exercise(session, catalog('Barbell Bench Press'))
        last = entry.sets.last()
        last.weight, last.reps = Decimal('120'), 6
        last.save()
        new = services.add_set(entry)
        self.assertEqual((new.weight, new.reps, new.completed), (Decimal('120'), 6, False))

    def test_sets_added_to_a_finished_workout_count_as_done(self):
        session = log_workout(self.user, catalog('Push-Up'), [(None, 15, None, True)])
        new = services.add_set(session.entries.get())
        self.assertTrue(new.completed)
        entry = services.add_exercise(session, catalog('Crunch Floor'))
        self.assertTrue(all(not s.completed for s in entry.sets.all()))  # no history: targets only, to fill in

    def test_moving_a_workout_to_another_day_keeps_its_length(self):
        session = log_workout(self.user, catalog('Push-Up'), [(None, 15, None, True)])
        length = session.duration
        services.set_session_date(session, date(2026, 11, 2))
        self.assertEqual(timezone.localtime(session.started_at).date(), date(2026, 11, 2))
        self.assertEqual(session.duration, length)


class TemplateRuleTests(TestCase):
    def setUp(self):
        self.user = make_user()

    def test_copying_an_example_gives_an_editable_copy_with_a_free_name(self):
        push = WorkoutTemplate.objects.get(name='Push Day')
        first = services.copy_template(self.user, push)
        second = services.copy_template(self.user, push)
        self.assertEqual((first.name, second.name), ('Push Day', 'Push Day (2)'))
        self.assertEqual(first.owner, self.user)
        self.assertEqual(first.items.count(), push.items.count())

    def test_template_from_a_session_keeps_exercises_and_set_counts(self):
        session = log_workout(self.user, catalog('Push-Up'), [(None, 12, None, True), (None, 15, None, True)])
        template = services.template_from_session(self.user, session, 'Home day')
        item = template.items.get()
        self.assertEqual((item.exercise.name, item.target_sets, item.target_reps), ('Push-Up', 2, 15))

    def test_template_from_a_long_session_caps_the_set_count(self):
        # Regression (PR #72 review): a workout can log up to 20 sets, but a template's target is at most 10.
        session = log_workout(self.user, catalog('Push-Up'), [(None, 12, None, True)] * MAX_SETS_PER_ENTRY)
        item = services.template_from_session(self.user, session, 'Long day').items.get()
        self.assertEqual(item.target_sets, MAX_TEMPLATE_SETS)

    def test_template_cap(self):
        for number in range(services.MAX_TEMPLATES):
            WorkoutTemplate.objects.create(owner=self.user, name=f'T{number}')
        with self.assertRaises(services.WorkoutError):
            services.check_can_create_template(self.user)

    def test_name_taken_includes_built_ins(self):
        self.assertTrue(services.name_taken(Exercise, self.user, '  push-up '))
        self.assertFalse(services.name_taken(Exercise, self.user, 'Zercher Squat'))


class CapLockTests(TestCase):
    """Each capped insert locks the row the cap belongs to (PR #72 review: concurrent requests could pass the count)."""

    def test_every_capped_insert_locks_its_parent(self):
        user = make_user()
        session = log_workout(user, catalog('Push-Up'), [(None, 10, None, True)], finished=False)
        entry = session.entries.get()
        template = WorkoutTemplate.objects.create(owner=user, name='Mine')
        with mock.patch.object(services, '_lock', wraps=services._lock) as lock:
            services.add_exercise(session, catalog('Power Point Plank'))
            services.add_set(entry)
            services.add_template_item(template, catalog('Power Point Plank'))
            with transaction.atomic():
                services.check_can_create_exercise(user)
            services.copy_template(user, template)
            services.template_from_session(user, session, 'From workout')
        self.assertEqual([call.args[0] for call in lock.call_args_list], [session, entry, template, user, user, user])


@skipUnless(connection.features.has_select_for_update, 'Needs row locks (PostgreSQL, as in CI and production).')
class CapRaceTests(TransactionTestCase):
    def test_a_second_request_waits_and_then_sees_the_cap(self):
        user = make_user()
        WorkoutTemplate.objects.bulk_create(
            WorkoutTemplate(owner=user, name=f'T{number}') for number in range(MAX_TEMPLATES - 1)
        )
        first_holds_lock, first_may_commit = threading.Event(), threading.Event()
        outcome = []

        def first():
            try:
                with transaction.atomic():
                    services.check_can_create_template(user)
                    WorkoutTemplate.objects.create(owner=user, name='Last one')
                    first_holds_lock.set()
                    first_may_commit.wait(10)
            finally:
                connection.close()

        def second():
            try:
                first_holds_lock.wait(10)
                with transaction.atomic():
                    services.check_can_create_template(user)
                    outcome.append('allowed')
            except services.WorkoutError:
                outcome.append('refused')
            finally:
                connection.close()

        threads = [threading.Thread(target=first), threading.Thread(target=second)]
        for thread in threads:
            thread.start()
        first_holds_lock.wait(10)
        threads[1].join(1)
        self.assertTrue(threads[1].is_alive(), 'the second check did not wait for the first to finish')
        first_may_commit.set()
        for thread in threads:
            thread.join(10)
        self.assertEqual(outcome, ['refused'])
        self.assertEqual(WorkoutTemplate.objects.filter(owner=user).count(), MAX_TEMPLATES)


class ProgressTests(TestCase):
    """D-9 scenario "Next plan reflects progress"."""

    def setUp(self):
        self.user = make_user()
        self.week_start = date(2026, 11, 30)  # a Monday
        self.last_week = timezone.make_aware(datetime(2026, 11, 25, 18, 0))

    def plan(self, name, sets, reps):
        return [{'day': 'Monday', 'name': 'Day', 'exercises': [{'name': name, 'sets': sets, 'reps': reps}]}]

    def test_parse_target(self):
        self.assertEqual(services.parse_target('8-12'), (8, 12, 'reps'))
        self.assertEqual(services.parse_target('30-45 sec'), (30, 45, 'sec'))
        self.assertEqual(services.parse_target('20 min'), (1200, 1200, 'sec'))
        self.assertEqual(services.parse_target('10'), (10, 10, 'reps'))
        self.assertEqual(services.parse_target(''), (10, 10, 'reps'))

    def test_hitting_every_prescribed_rep_suggests_more_weight(self):
        sets = [(Decimal('135'), 12, None, True)] * 3
        log_workout(self.user, catalog('Barbell Bench Press'), sets, started_at=self.last_week)
        tips = services.plan_progress(self.user, self.plan('Barbell Bench Press', 3, '8-12'), self.week_start)
        self.assertEqual(tips, {'Barbell Bench Press': 'You hit every rep last week at 135 lb. Try 140 lb.'})

    def test_weight_suggestion_uses_only_sets_that_hit_the_target(self):
        # Regression (PR #72 review): the top weight came from every done set, so one heavy set that missed the
        # target (or a single heavy set among lighter ones) earned a jump from that heavy weight.
        bench = catalog('Barbell Bench Press')
        sets = [(Decimal('50'), 12, None, True)] * 3 + [(Decimal('100'), 3, None, True)]
        log_workout(self.user, bench, sets, started_at=self.last_week)
        squat = catalog('Barbell Full Squat')
        sets = [(Decimal('135'), 12, None, True)] * 2 + [(Decimal('185'), 12, None, True)]
        log_workout(self.user, squat, sets, started_at=self.last_week)
        plan = self.plan('Barbell Bench Press', 3, '8-12') + self.plan('Barbell Full Squat', 3, '8-12')
        tips = services.plan_progress(self.user, plan, self.week_start)
        self.assertEqual(tips['Barbell Bench Press'], 'You hit every rep last week at 50 lb. Try 55 lb.')
        self.assertEqual(tips['Barbell Full Squat'], 'You hit every rep last week at 135 lb. Try 140 lb.')

    def test_missing_reps_or_sets_earns_no_suggestion(self):
        bench = catalog('Barbell Bench Press')
        log_workout(
            self.user,
            bench,
            [(Decimal('135'), 12, None, True)] * 2 + [(Decimal('135'), 9, None, True)],
            started_at=self.last_week,
        )
        log_workout(self.user, catalog('Push-Up'), [(None, 20, None, True)] * 2, started_at=self.last_week)
        plan = self.plan('Barbell Bench Press', 3, '8-12') + self.plan('Push-Up', 3, '8-12')
        self.assertEqual(services.plan_progress(self.user, plan, self.week_start), {})

    def test_bodyweight_and_timed_suggestions(self):
        log_workout(self.user, catalog('Push-Up'), [(None, 12, None, True)] * 3, started_at=self.last_week)
        log_workout(self.user, catalog('Power Point Plank'), [(None, None, 45, True)] * 3, started_at=self.last_week)
        log_workout(self.user, catalog('Run'), [(None, None, 1800, True)], started_at=self.last_week)
        plan = (
            self.plan('Push-Up', 3, '8-12')
            + self.plan('Power Point Plank', 3, '30-45 sec')
            + self.plan('Run', 1, '30 min')
        )
        tips = services.plan_progress(self.user, plan, self.week_start)
        self.assertEqual(tips['Push-Up'], 'You hit every rep last week. Try 14 reps a set.')
        self.assertEqual(tips['Power Point Plank'], 'You held every set last week. Try 55 seconds.')
        self.assertEqual(tips['Run'], 'You finished every set last week. Try 32 minutes.')

    def test_only_last_weeks_finished_workouts_by_this_user_count(self):
        sets = [(Decimal('135'), 12, None, True)] * 3
        bench = catalog('Barbell Bench Press')
        log_workout(self.user, bench, sets, started_at=self.last_week - timedelta(days=7))  # two weeks ago
        log_workout(self.user, bench, sets, started_at=self.last_week + timedelta(days=6))  # this week
        log_workout(self.user, bench, sets, started_at=self.last_week, finished=False)  # never finished
        log_workout(make_user('other'), bench, sets, started_at=self.last_week)
        plan = self.plan('Barbell Bench Press', 3, '8-12')
        self.assertEqual(services.plan_progress(self.user, plan, self.week_start), {})

    def test_no_plan_no_queries(self):
        with self.assertNumQueries(0):
            self.assertEqual(services.plan_progress(self.user, [{'exercises': []}], self.week_start), {})


class TemplateTagTests(TestCase):
    def test_duration(self):
        self.assertEqual(duration(timedelta(seconds=20)), 'under a minute')
        self.assertEqual(duration(timedelta(minutes=42)), '42 min')
        self.assertEqual(duration(timedelta(minutes=65)), '1 h 5 min')
        self.assertEqual(duration(timedelta(hours=2)), '2 h')
        self.assertEqual(duration('soon'), '')

    def test_pounds_and_weight(self):
        self.assertEqual(pounds(Decimal('12345.6')), '12,346')
        self.assertEqual(pounds(None), '')
        self.assertEqual(weight(Decimal('135.00')), '135')
        self.assertEqual(weight(Decimal('137.50')), '137.5')
        self.assertEqual(weight(None), '')

    def test_set_text(self):
        self.assertEqual(set_text(ExerciseSet(weight=Decimal('135'), reps=8)), '135 lb × 8')
        self.assertEqual(set_text(ExerciseSet(reps=12)), '12 reps')
        self.assertEqual(set_text(ExerciseSet(seconds=45)), '45 s')
