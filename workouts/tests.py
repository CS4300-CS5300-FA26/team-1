"""Workout logging pages (story D-9): starting, logging, finishing, cancelling, editing, history, the exercise
library, templates, and privacy. The Gherkin scenarios are in features/workout_logging.feature."""

from datetime import timedelta
from decimal import Decimal
from unittest import mock

from django.contrib.auth.models import User
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from core.models import UserProfile
from plans.models import WeeklyPlan
from plans.starter import starter_plan

from . import views
from .models import Exercise, ExerciseSet, SessionExercise, TemplateExercise, WorkoutSession, WorkoutTemplate
from .test_services import PASSWORD, catalog, log_workout

JSON = {'Accept': 'application/json'}


class WorkoutTestBase(TestCase):
    def setUp(self):
        self.user = self.make_user('lifter')
        self.client.force_login(self.user)

    def make_user(self, username, onboarded=True):
        user = User.objects.create_user(username, f'{username}@example.com', PASSWORD)
        UserProfile.objects.create(
            user=user,
            onboarding_completed=onboarded,
            goal='build_muscle',
            height_inches=70,
            weight=Decimal('180'),
            experience_level='beginner',
            weekly_food_budget=Decimal('60'),
            equipment=['dumbbells', 'barbell'],
        )
        return user

    def start(self, template=None):
        data = {'template': template.pk} if template else {}
        response = self.client.post(reverse('workout_start'), data)
        return WorkoutSession.objects.filter(user=self.user, finished_at__isnull=True).first(), response

    def post_set(self, exercise_set, json=True, **values):
        data = {f'set-{exercise_set.pk}-{key}': value for key, value in values.items()}
        return self.client.post(
            reverse('workout_update_set', args=[exercise_set.pk]), data, headers=JSON if json else None
        )


class AccessTests(WorkoutTestBase):
    def test_every_page_needs_a_login(self):
        self.client.logout()
        for name, args in (
            ('workouts', []),
            ('workout_history', []),
            ('exercise_list', []),
            ('workout_templates', []),
            ('workout_session', [1]),
        ):
            with self.subTest(page=name):
                url = reverse(name, args=args)
                self.assertRedirects(self.client.get(url), f'{reverse("login")}?next={url}')

    def test_changes_are_post_only(self):
        session, _ = self.start()
        entry_set = ExerciseSet.objects.create(
            entry=SessionExercise.objects.create(session=session, exercise=catalog('Push-Up'))
        )
        for name, args in (
            ('workout_start', []),
            ('workout_finish', [session.pk]),
            ('workout_cancel', [session.pk]),
            ('workout_update_set', [entry_set.pk]),
            ('workout_delete_set', [entry_set.pk]),
            ('workout_add_set', [entry_set.entry_id]),
        ):
            with self.subTest(view=name):
                self.assertEqual(self.client.get(reverse(name, args=args)).status_code, 405)

    def test_posts_need_a_csrf_token(self):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.user)
        self.assertEqual(client.post(reverse('workout_start')).status_code, 403)
        self.assertFalse(WorkoutSession.objects.exists())

    def test_another_users_workouts_are_404_and_unchanged(self):
        other = self.make_user('other')
        theirs = log_workout(other, catalog('Barbell Bench Press'), [(Decimal('100'), 5, None, True)])
        their_set = ExerciseSet.objects.get(entry__session=theirs)
        their_entry = their_set.entry
        requests = [
            ('get', reverse('workout_session', args=[theirs.pk]), {}),
            ('post', reverse('workout_delete', args=[theirs.pk]), {'confirmed': 'yes'}),
            ('post', reverse('workout_cancel', args=[theirs.pk]), {'confirmed': 'yes'}),
            ('post', reverse('workout_finish', args=[theirs.pk]), {}),
            ('post', reverse('workout_details', args=[theirs.pk]), {'name': 'Mine now', 'date': '2026-12-01'}),
            ('post', reverse('workout_update_set', args=[their_set.pk]), {f'set-{their_set.pk}-reps': '99'}),
            ('post', reverse('workout_delete_set', args=[their_set.pk]), {}),
            ('post', reverse('workout_add_set', args=[their_entry.pk]), {}),
            ('post', reverse('workout_remove_entry', args=[their_entry.pk]), {'confirmed': 'yes'}),
            (
                'post',
                reverse('workout_update_rest', args=[their_entry.pk]),
                {f'rest-{their_entry.pk}-rest_seconds': '60'},
            ),
            ('get', reverse('workout_add_exercise', args=[theirs.pk]), {}),
            ('post', reverse('workout_save_template', args=[theirs.pk]), {'name': 'Stolen'}),
        ]
        for method, url, data in requests:
            with self.subTest(url=url, method=method):
                self.assertEqual(getattr(self.client, method)(url, data).status_code, 404)
        theirs.refresh_from_db()
        their_set.refresh_from_db()
        self.assertEqual((theirs.name, their_set.reps), ('Workout', 5))
        self.assertEqual(ExerciseSet.objects.filter(entry__session=theirs).count(), 1)
        self.assertFalse(WorkoutTemplate.objects.filter(owner=self.user).exists())

    def test_history_and_hub_only_show_your_workouts(self):
        log_workout(self.make_user('other'), catalog('Push-Up'), [(None, 10, None, True)], name='Secret session')
        log_workout(self.user, catalog('Push-Up'), [(None, 10, None, True)], name='My session')
        for page in ('workout_history', 'workouts'):
            with self.subTest(page=page):
                response = self.client.get(reverse(page))
                self.assertContains(response, 'My session')
                self.assertNotContains(response, 'Secret session')


class StartTests(WorkoutTestBase):
    def test_empty_workout(self):
        session, response = self.start()
        self.assertRedirects(response, reverse('workout_session', args=[session.pk]))
        self.assertEqual(session.name, 'Workout')
        self.assertFalse(session.entries.exists())

    def test_from_an_example_template(self):
        push = WorkoutTemplate.objects.get(name='Push Day')
        session, _ = self.start(push)
        self.assertEqual(session.name, 'Push Day')
        self.assertEqual(session.entries.count(), push.items.count())
        page = self.client.get(reverse('workout_session', args=[session.pk]))
        self.assertContains(page, 'Barbell Bench Press')
        self.assertContains(page, 'Finish workout')

    def test_a_second_start_resumes_the_first(self):
        first, _ = self.start()
        response = self.client.post(reverse('workout_start'), follow=True)
        self.assertRedirects(response, reverse('workout_session', args=[first.pk]))
        self.assertContains(response, 'already have a workout in progress')
        self.assertEqual(WorkoutSession.objects.count(), 1)

    def test_someone_elses_template_or_a_bad_id(self):
        theirs = WorkoutTemplate.objects.create(owner=self.make_user('other'), name='Theirs')
        self.assertEqual(self.client.post(reverse('workout_start'), {'template': theirs.pk}).status_code, 404)
        self.assertRedirects(self.client.post(reverse('workout_start'), {'template': 'x'}), reverse('workouts'))
        self.assertFalse(WorkoutSession.objects.exists())

    @override_settings(
        AUTH_THROTTLE={**__import__('django.conf').conf.settings.AUTH_THROTTLE, 'workout_start': (1, 3600)}
    )
    def test_starting_is_rate_limited_per_user(self):
        session, _ = self.start()
        self.client.post(reverse('workout_cancel', args=[session.pk]), {'confirmed': 'yes'})
        with self.assertLogs('accounts.security', level='WARNING'):
            response = self.client.post(reverse('workout_start'), follow=True)
        self.assertContains(response, 'started a lot of workouts in the last hour')
        self.assertFalse(WorkoutSession.objects.exists())

    def save_plan(self, days):
        today = timezone.localdate()
        WeeklyPlan.objects.create(
            user=self.user, week_start=today - timedelta(days=today.weekday()), data={'days': days}
        )

    def plan_day(self, exercises):
        return {'day': 'Monday', 'name': 'Upper Body A', 'exercises': exercises}

    def test_from_todays_plan(self):
        day = self.plan_day(
            [
                {'name': 'Dumbbell Bench Press', 'sets': 3, 'reps': '8-12'},
                {'name': 'Power Point Plank', 'sets': 2, 'reps': '30-45 sec'},
                {'name': 'Not In The Catalog', 'sets': 3, 'reps': '10'},
            ]
        )
        self.save_plan([day] * 7)
        response = self.client.post(reverse('workout_start_today'))
        session = WorkoutSession.objects.get()
        self.assertRedirects(response, reverse('workout_session', args=[session.pk]))
        self.assertEqual(session.name, 'Upper Body A')
        entries = list(session.entries.all())
        self.assertEqual([e.exercise.name for e in entries], ['Dumbbell Bench Press', 'Power Point Plank'])
        self.assertEqual([s.reps for s in entries[0].sets.all()], [8, 8, 8])
        self.assertEqual([s.seconds for s in entries[1].sets.all()], [30, 30])

    def test_today_is_a_rest_day(self):
        self.save_plan([self.plan_day([])] * 7)
        response = self.client.post(reverse('workout_start_today'), follow=True)
        self.assertContains(response, 'rest day')
        self.assertFalse(WorkoutSession.objects.exists())

    def test_today_never_generates_a_plan(self):
        # Regression (PR #72 review): with no saved plan, starting today's workout generated one, which can call the
        # AI trainer, before the start throttle was checked. It now uses the starter plan, as Today's Workout does
        # when generation fails.
        today = timezone.localdate()
        with (
            mock.patch('plans.services.get_weekly_plan') as generate,
            mock.patch('plans.ai_trainer.improve_plan') as ai,
        ):
            response = self.client.post(reverse('workout_start_today'), follow=True)
        generate.assert_not_called()
        ai.assert_not_called()
        self.assertFalse(WeeklyPlan.objects.exists())
        day = starter_plan()['days'][today.weekday()]
        if day['exercises']:
            session = WorkoutSession.objects.get()
            self.assertEqual(session.name, day['name'])
            self.assertEqual(session.entries.count(), len(day['exercises']))
        else:
            self.assertContains(response, 'rest day')
            self.assertFalse(WorkoutSession.objects.exists())

    def test_today_needs_onboarding(self):
        self.client.force_login(self.make_user('newbie', onboarded=False))
        self.assertRedirects(
            self.client.post(reverse('workout_start_today')), reverse('onboarding'), fetch_redirect_response=False
        )

    def test_hub_offers_todays_plan_from_the_saved_week(self):
        today = timezone.localdate()
        days = [{'day': 'X', 'name': 'Rest', 'exercises': []} for _ in range(7)]
        days[today.weekday()] = self.plan_day([{'name': 'Push-Up', 'sets': 3, 'reps': '8-12'}])
        WeeklyPlan.objects.create(
            user=self.user, week_start=today - timedelta(days=today.weekday()), data={'days': days}
        )
        response = self.client.get(reverse('workouts'))
        self.assertContains(response, "Today's plan")
        self.assertContains(response, 'Upper Body A')
        self.assertContains(response, f'action="{reverse("workout_start_today")}"')

    def test_todays_workout_page_offers_logging(self):
        response = self.client.get(reverse('workout'))
        if response.context['day']['exercises']:
            self.assertContains(response, 'Log this workout')
            session, _ = self.start()
            self.assertContains(self.client.get(reverse('workout')), 'Resume logging')


class LoggingTests(WorkoutTestBase):
    def setUp(self):
        super().setUp()
        self.session, _ = self.start(WorkoutTemplate.objects.get(name='Push Day'))
        self.entry = self.session.entries.first()  # Barbell Bench Press, 4 x 8
        self.first = self.entry.sets.first()

    def test_saving_a_set_as_json(self):
        response = self.post_set(self.first, weight='135', reps='8', completed='on')
        self.assertEqual(response.json(), {'ok': True, 'completed': True, 'rest_seconds': 90})
        self.first.refresh_from_db()
        self.assertEqual((self.first.weight, self.first.reps, self.first.completed), (Decimal('135'), 8, True))

    def test_saving_a_set_without_javascript(self):
        response = self.post_set(self.first, json=False, weight='140', reps='6', completed='on')
        self.assertRedirects(response, f'{reverse("workout_session", args=[self.session.pk])}#entry-{self.entry.pk}')
        self.first.refresh_from_db()
        self.assertEqual(self.first.weight, Decimal('140'))

    def test_a_done_set_needs_reps(self):
        response = self.post_set(self.first, weight='135', reps='', completed='on')
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()['errors'], {'reps': ['Enter your reps before marking the set done.']})
        response = self.post_set(self.first, json=False, reps='', completed='on')
        self.assertRedirects(response, f'{reverse("workout_session", args=[self.session.pk])}#entry-{self.entry.pk}')
        self.first.refresh_from_db()
        self.assertFalse(self.first.completed)

    def test_out_of_range_values_are_refused(self):
        for values in (
            {'weight': '-5', 'reps': '8'},
            {'weight': '5000', 'reps': '8'},
            {'reps': '-1'},
            {'reps': 'lots'},
        ):
            with self.subTest(values=values):
                self.assertEqual(self.post_set(self.first, **values).status_code, 400)

    def test_timed_sets_record_seconds(self):
        entry = SessionExercise.objects.create(session=self.session, exercise=catalog('Power Point Plank'))
        plank = ExerciseSet.objects.create(entry=entry)
        self.assertEqual(self.post_set(plank, seconds='', completed='on').status_code, 400)
        self.assertTrue(self.post_set(plank, seconds='60', completed='on').json()['ok'])
        plank.refresh_from_db()
        self.assertEqual(plank.seconds, 60)

    def test_rest_time_per_exercise(self):
        url = reverse('workout_update_rest', args=[self.entry.pk])
        self.assertEqual(
            self.client.post(url, {f'rest-{self.entry.pk}-rest_seconds': '120'}, headers=JSON).json()['rest_seconds'],
            120,
        )
        self.assertEqual(
            self.client.post(url, {f'rest-{self.entry.pk}-rest_seconds': '7'}, headers=JSON).status_code, 400
        )
        self.assertRedirects(
            self.client.post(url, {f'rest-{self.entry.pk}-rest_seconds': '0'}),
            f'{reverse("workout_session", args=[self.session.pk])}#entry-{self.entry.pk}',
        )
        self.entry.refresh_from_db()
        self.assertEqual(self.entry.rest_seconds, 0)
        self.assertEqual(self.post_set(self.first, reps='8', completed='on').json()['rest_seconds'], 0)

    def test_add_and_delete_sets_and_remove_an_exercise(self):
        self.client.post(reverse('workout_add_set', args=[self.entry.pk]))
        self.assertEqual(self.entry.sets.count(), 5)
        self.client.post(reverse('workout_delete_set', args=[self.first.pk]))
        self.assertEqual(self.entry.sets.count(), 4)
        url = reverse('workout_remove_entry', args=[self.entry.pk])
        # Regression (PR #72 review): without JavaScript's dialog the first POST removed it without asking.
        response = self.client.post(url)
        self.assertContains(response, 'Remove Barbell Bench Press?')
        self.assertContains(response, 'name="confirmed" value="yes"')
        self.assertTrue(SessionExercise.objects.filter(pk=self.entry.pk).exists())
        self.client.post(url, {'confirmed': 'yes'})
        self.assertFalse(SessionExercise.objects.filter(pk=self.entry.pk).exists())

    def test_picker_lists_built_in_and_own_exercises_with_filters(self):
        mine = Exercise.objects.create(owner=self.user, name='Sandbag Carry', category='full_body')
        theirs = Exercise.objects.create(owner=self.make_user('other'), name='Secret Lift', category='full_body')
        url = reverse('workout_add_exercise', args=[self.session.pk])
        page = self.client.get(url, {'category': 'full_body'})
        self.assertContains(page, 'Sandbag Carry')
        self.assertNotContains(page, 'Secret Lift')
        self.assertNotContains(self.client.get(url, {'q': 'secret'}), 'Secret Lift')
        filtered = self.client.get(url, {'category': 'core', 'q': 'plank'})
        self.assertContains(filtered, '>Power Point Plank')
        self.assertNotContains(filtered, 'Barbell Bench Press')
        self.client.post(url, {'exercise': mine.pk})
        self.assertTrue(self.session.entries.filter(exercise=mine).exists())
        self.assertEqual(self.client.post(url, {'exercise': theirs.pk}).status_code, 404)
        self.assertRedirects(self.client.post(url, {'exercise': ''}), url)

    def test_logger_shows_last_time_in_the_previous_column(self):
        log_workout(
            self.user,
            catalog('Dumbbell Lateral Raise'),
            [(Decimal('15'), 12, None, True)],
            started_at=timezone.now() - timedelta(days=3),
        )
        session = WorkoutSession.objects.get(pk=self.session.pk)
        session.started_at = timezone.now()
        session.save()
        self.client.post(
            reverse('workout_add_exercise', args=[session.pk]), {'exercise': catalog('Dumbbell Lateral Raise').pk}
        )
        page = self.client.get(reverse('workout_session', args=[session.pk]))
        self.assertContains(page, '15 lb × 12')
        self.assertContains(page, 'name="set-')
        self.assertContains(page, 'data-rest-timer')


class FinishCancelDeleteTests(WorkoutTestBase):
    def setUp(self):
        super().setUp()
        self.session, _ = self.start(WorkoutTemplate.objects.get(name='Pull Day'))
        self.first = ExerciseSet.objects.filter(entry__session=self.session).first()

    def test_finish_saves_done_sets_and_shows_a_summary(self):
        self.post_set(self.first, weight='100', reps='10', completed='on')
        response = self.client.post(reverse('workout_finish', args=[self.session.pk]), follow=True)
        self.assertContains(response, 'Workout saved: 1 exercise, 1 set.')
        self.assertContains(response, '100 lb × 10')
        self.session.refresh_from_db()
        self.assertFalse(self.session.is_active)
        self.assertEqual(ExerciseSet.objects.filter(entry__session=self.session).count(), 1)
        self.assertContains(self.client.get(reverse('workout_history')), 'Pull Day')

    def test_finish_without_a_done_set_is_refused(self):
        response = self.client.post(reverse('workout_finish', args=[self.session.pk]), follow=True)
        self.assertContains(response, 'Tick at least one set as done')
        self.session.refresh_from_db()
        self.assertTrue(self.session.is_active)

    def test_cancel_asks_first_then_discards(self):
        url = reverse('workout_cancel', args=[self.session.pk])
        response = self.client.post(url)
        self.assertContains(response, 'Cancel this workout?')
        self.assertContains(response, 'name="confirmed" value="yes"')
        self.assertTrue(WorkoutSession.objects.filter(pk=self.session.pk).exists())

        response = self.client.post(url, {'confirmed': 'yes'}, follow=True)
        self.assertRedirects(response, reverse('workouts'))
        self.assertContains(response, 'Workout cancelled.')
        self.assertFalse(WorkoutSession.objects.filter(pk=self.session.pk).exists())
        self.assertFalse(ExerciseSet.objects.filter(entry__session_id=self.session.pk).exists())

    def test_the_cancel_button_has_a_confirmation_dialog(self):
        page = self.client.get(reverse('workout_session', args=[self.session.pk]))
        self.assertContains(page, 'data-confirm="Cancel this workout?')
        self.assertContains(page, 'data-confirm-dialog')

    def test_finished_workouts_cant_be_cancelled_and_live_ones_cant_be_deleted(self):
        self.client.post(reverse('workout_delete', args=[self.session.pk]), {'confirmed': 'yes'})
        self.assertTrue(WorkoutSession.objects.filter(pk=self.session.pk).exists())
        self.post_set(self.first, reps='10', completed='on')
        self.client.post(reverse('workout_finish', args=[self.session.pk]))
        self.client.post(reverse('workout_cancel', args=[self.session.pk]), {'confirmed': 'yes'})
        self.assertTrue(WorkoutSession.objects.filter(pk=self.session.pk).exists())

    def test_delete_a_logged_workout_after_confirming(self):
        self.post_set(self.first, reps='10', completed='on')
        self.client.post(reverse('workout_finish', args=[self.session.pk]))
        url = reverse('workout_delete', args=[self.session.pk])
        self.assertContains(self.client.post(url), 'This can’t be undone.')
        self.assertRedirects(self.client.post(url, {'confirmed': 'yes'}), reverse('workout_history'))
        self.assertFalse(WorkoutSession.objects.filter(pk=self.session.pk).exists())


class EditLoggedWorkoutTests(WorkoutTestBase):
    def setUp(self):
        super().setUp()
        self.session = log_workout(
            self.user, catalog('Barbell Full Squat'), [(Decimal('185'), 5, None, True)], name='Legs'
        )
        self.set = ExerciseSet.objects.get(entry__session=self.session)

    def test_summary_then_editor(self):
        summary = self.client.get(reverse('workout_session', args=[self.session.pk]))
        self.assertContains(summary, '185 lb × 5')
        self.assertNotContains(summary, f'name="set-{self.set.pk}-weight"')
        editor = self.client.get(reverse('workout_session', args=[self.session.pk]), {'edit': '1'})
        self.assertContains(editor, f'name="set-{self.set.pk}-weight"')
        self.assertContains(editor, 'value="185"')
        self.assertContains(editor, 'Done editing')

    def test_editing_a_set_and_adding_one(self):
        self.assertEqual(self.post_set(self.set, weight='195', reps='5', completed='on').json()['rest_seconds'], 0)
        self.client.post(reverse('workout_add_set', args=[self.set.entry_id]))
        sets = list(ExerciseSet.objects.filter(entry__session=self.session))
        self.assertEqual(
            [(s.weight, s.reps, s.completed) for s in sets], [(Decimal('195'), 5, True), (Decimal('195'), 5, True)]
        )

    def test_rename_and_move_the_date(self):
        response = self.client.post(
            reverse('workout_details', args=[self.session.pk]),
            {'name': 'Heavy legs', 'date': '2026-11-20', 'notes': 'Felt strong'},
            follow=True,
        )
        self.assertContains(response, 'Workout details saved.')
        self.session.refresh_from_db()
        self.assertEqual((self.session.name, self.session.notes), ('Heavy legs', 'Felt strong'))
        self.assertEqual(timezone.localtime(self.session.started_at).date().isoformat(), '2026-11-20')

    def test_future_dates_and_blank_names_are_refused(self):
        tomorrow = (timezone.localdate() + timedelta(days=1)).isoformat()
        response = self.client.post(
            reverse('workout_details', args=[self.session.pk]), {'name': 'X', 'date': tomorrow}, follow=True
        )
        self.assertContains(response, 'can&#x27;t be in the future')
        response = self.client.post(
            reverse('workout_details', args=[self.session.pk]), {'name': '', 'date': '2026-11-20'}, follow=True
        )
        self.assertContains(response, 'Check the workout name and date.')
        self.session.refresh_from_db()
        self.assertEqual(self.session.name, 'Legs')

    def test_save_as_template(self):
        response = self.client.post(reverse('workout_save_template', args=[self.session.pk]), {'name': 'Squat day'})
        template = WorkoutTemplate.objects.get(owner=self.user)
        self.assertRedirects(response, reverse('workout_template', args=[template.pk]))
        self.assertEqual(template.items.get().exercise.name, 'Barbell Full Squat')
        response = self.client.post(reverse('workout_save_template', args=[self.session.pk]), {'name': ''}, follow=True)
        self.assertContains(response, 'Give the template a name')


class HistoryTests(WorkoutTestBase):
    def test_empty_history_invites_a_first_workout(self):
        response = self.client.get(reverse('workout_history'))
        self.assertContains(response, 'No workouts logged yet.')

    def test_paged_newest_first_without_the_one_in_progress(self):
        for day in range(25):
            log_workout(
                self.user,
                catalog('Push-Up'),
                [(None, 10, None, True)],
                started_at=timezone.now() - timedelta(days=day + 1),
                name=f'Day {day}',
            )
        self.start()
        first = self.client.get(reverse('workout_history'))
        self.assertContains(first, 'Day 0')
        self.assertNotContains(first, 'Day 24')
        self.assertContains(first, 'Page 1 of 2')
        self.assertContains(self.client.get(reverse('workout_history'), {'page': 2}), 'Day 24')


class ExerciseLibraryTests(WorkoutTestBase):
    def test_create_edit_and_delete_your_own(self):
        response = self.client.post(
            reverse('exercise_create'),
            {'name': '  Sled   Push ', 'category': 'legs', 'equipment': 'none', 'tracking': 'time'},
        )
        self.assertRedirects(response, reverse('exercise_list'))
        sled = Exercise.objects.get(owner=self.user)
        self.assertEqual(sled.name, 'Sled Push')
        self.client.post(
            reverse('exercise_edit', args=[sled.pk]),
            {'name': 'Sled Drag', 'category': 'legs', 'equipment': 'none', 'tracking': 'time'},
        )
        sled.refresh_from_db()
        self.assertEqual(sled.name, 'Sled Drag')
        self.assertContains(self.client.post(reverse('exercise_delete', args=[sled.pk])), 'Delete “Sled Drag”?')
        self.client.post(reverse('exercise_delete', args=[sled.pk]), {'confirmed': 'yes'})
        self.assertFalse(Exercise.objects.filter(pk=sled.pk).exists())

    def test_names_must_be_new_to_you(self):
        response = self.client.post(
            reverse('exercise_create'),
            {'name': 'push-up', 'category': 'chest', 'equipment': 'none', 'tracking': 'reps'},
        )
        self.assertContains(response, 'You already have an exercise with this name.')

    def test_built_in_and_other_users_exercises_cant_be_changed(self):
        theirs = Exercise.objects.create(owner=self.make_user('other'), name='Theirs', category='core')
        for exercise in (catalog('Power Point Plank'), theirs):
            with self.subTest(exercise=exercise.name):
                self.assertEqual(self.client.get(reverse('exercise_edit', args=[exercise.pk])).status_code, 404)
                self.assertEqual(
                    self.client.post(reverse('exercise_delete', args=[exercise.pk]), {'confirmed': 'yes'}).status_code,
                    404,
                )

    def test_exercises_in_your_history_cant_be_deleted(self):
        mine = Exercise.objects.create(owner=self.user, name='Mine', category='core', tracking='reps')
        log_workout(self.user, mine, [(None, 10, None, True)])
        response = self.client.post(reverse('exercise_delete', args=[mine.pk]), {'confirmed': 'yes'}, follow=True)
        self.assertContains(response, 'is in your workout history')
        self.assertTrue(Exercise.objects.filter(pk=mine.pk).exists())

    def test_creating_from_a_workout_adds_it_there(self):
        session, _ = self.start()
        response = self.client.post(
            f'{reverse("exercise_create")}?session={session.pk}',
            {
                'name': 'Farmer Carry',
                'category': 'full_body',
                'equipment': 'dumbbells',
                'tracking': 'weight_reps',
                'session': session.pk,
            },
        )
        entry = session.entries.get()
        self.assertRedirects(response, f'{reverse("workout_session", args=[session.pk])}#entry-{entry.pk}')
        self.assertEqual(entry.exercise.name, 'Farmer Carry')

    def test_cant_add_to_someone_elses_workout(self):
        theirs, _ = WorkoutSession.objects.get_or_create(user=self.make_user('other'), name='Theirs')
        self.client.post(
            f'{reverse("exercise_create")}?session={theirs.pk}',
            {'name': 'Sneaky', 'category': 'core', 'equipment': 'none', 'tracking': 'reps', 'session': theirs.pk},
        )
        self.assertFalse(theirs.entries.exists())

    def test_library_lists_and_filters(self):
        page = self.client.get(reverse('exercise_list'), {'category': 'arms', 'q': 'hammer curl'})
        self.assertContains(page, 'Dumbbell Hammer Curl')
        self.assertNotContains(page, 'Barbell Full Squat')
        self.assertContains(self.client.get(reverse('exercise_list'), {'q': 'zzz'}), 'No exercises match')
        nonsense = self.client.get(reverse('exercise_list'), {'category': 'nonsense', 'q': 'full squat'})
        self.assertContains(nonsense, 'Barbell Full Squat')

    def test_library_filters_by_equipment_and_pages_keep_the_filters(self):
        page = self.client.get(reverse('exercise_list'), {'equipment': 'dumbbells', 'q': 'squat'})
        self.assertContains(page, 'Dumbbell Goblet Squat')
        self.assertNotContains(page, 'Barbell Full Squat')
        everything = self.client.get(reverse('exercise_list'))
        total = Exercise.objects.visible_to(self.user).count()
        self.assertContains(everything, f'{total} exercises, page 1 of')
        self.assertEqual(len(everything.context['exercises']), views.CATALOG_PAGE_SIZE)
        legs = self.client.get(reverse('exercise_list'), {'category': 'legs', 'equipment': 'barbell'})
        self.assertContains(legs, '?page=2&amp;equipment=barbell&amp;category=legs')
        self.assertContains(self.client.get(reverse('exercise_list'), {'page': '999'}), 'Page ')

    def test_exercise_page_shows_the_steps_and_the_data_licence(self):
        squat = catalog('Dumbbell Goblet Squat')
        page = self.client.get(reverse('exercise_detail', args=[squat.pk]))
        self.assertContains(page, '<h2 id="steps-heading">How to do it</h2>', html=True)
        self.assertContains(page, squat.steps[0])
        self.assertContains(page, 'MIT License')
        self.assertContains(page, 'Quads')

    def test_exercise_page_is_only_for_built_ins_and_your_own(self):
        mine = Exercise.objects.create(owner=self.user, name='Sandbag Carry', category='full_body')
        theirs = Exercise.objects.create(owner=self.make_user('other'), name='Secret Lift', category='full_body')
        self.assertContains(self.client.get(reverse('exercise_detail', args=[mine.pk])), 'Sandbag Carry')
        self.assertEqual(self.client.get(reverse('exercise_detail', args=[theirs.pk])).status_code, 404)


class TemplateTests(WorkoutTestBase):
    def test_build_a_template(self):
        response = self.client.post(reverse('workout_template_create'), {'name': 'Upper day', 'description': 'Mine'})
        template = WorkoutTemplate.objects.get(owner=self.user)
        self.assertRedirects(response, reverse('workout_template', args=[template.pk]))
        self.client.post(reverse('workout_template_add', args=[template.pk]), {'exercise': catalog('Push-Up').pk})
        self.client.post(
            reverse('workout_template_add', args=[template.pk]), {'exercise': catalog('Power Point Plank').pk}
        )
        push_up, plank = template.items.all()
        self.assertEqual((push_up.target_sets, push_up.target_reps, plank.target_reps), (3, 10, 30))
        self.client.post(
            reverse('workout_template_item', args=[push_up.pk]),
            {f'item-{push_up.pk}-target_sets': '5', f'item-{push_up.pk}-target_reps': '20'},
        )
        push_up.refresh_from_db()
        self.assertEqual((push_up.target_sets, push_up.target_reps), (5, 20))
        response = self.client.post(
            reverse('workout_template_item', args=[push_up.pk]),
            {f'item-{push_up.pk}-target_sets': '0', f'item-{push_up.pk}-target_reps': '20'},
            follow=True,
        )
        self.assertContains(response, 'Sets must be 1 to 10')
        self.client.post(reverse('workout_template_item_remove', args=[plank.pk]))
        self.assertEqual(template.items.count(), 1)
        page = self.client.get(reverse('workout_template', args=[template.pk]))
        self.assertContains(page, 'Delete template')
        self.client.post(reverse('workout_template', args=[template.pk]), {'name': 'Upper day 2', 'description': ''})
        template.refresh_from_db()
        self.assertEqual(template.name, 'Upper day 2')

    def test_your_own_push_day_beside_the_example_but_no_duplicates(self):
        self.client.post(reverse('workout_template_create'), {'name': 'Push day'})
        self.assertTrue(WorkoutTemplate.objects.filter(owner=self.user, name='Push day').exists())
        response = self.client.post(reverse('workout_template_create'), {'name': 'push DAY'})
        self.assertContains(response, 'You already have a template with this name.')

    def test_examples_are_read_only_but_can_be_copied(self):
        push = WorkoutTemplate.objects.get(name='Push Day')
        page = self.client.get(reverse('workout_template', args=[push.pk]))
        self.assertContains(page, 'Copy to my templates')
        self.assertNotContains(page, 'Delete template')
        self.client.post(reverse('workout_template', args=[push.pk]), {'name': 'Hijacked'})
        push.refresh_from_db()
        self.assertEqual(push.name, 'Push Day')
        item = push.items.all()[0]
        for url in (
            reverse('workout_template_add', args=[push.pk]),
            reverse('workout_template_item', args=[item.pk]),
            reverse('workout_template_item_remove', args=[item.pk]),
            reverse('workout_template_delete', args=[push.pk]),
        ):
            with self.subTest(url=url):
                self.assertEqual(
                    self.client.post(
                        url, {'confirmed': 'yes', 'exercise': catalog('Power Point Plank').pk}
                    ).status_code,
                    404,
                )
        response = self.client.post(reverse('workout_template_copy', args=[push.pk]))
        copy = WorkoutTemplate.objects.get(owner=self.user)
        self.assertRedirects(response, reverse('workout_template', args=[copy.pk]))
        self.assertEqual(copy.items.count(), push.items.count())

    def test_other_users_templates_are_invisible(self):
        theirs = WorkoutTemplate.objects.create(owner=self.make_user('other'), name='Private plan')
        self.assertEqual(self.client.get(reverse('workout_template', args=[theirs.pk])).status_code, 404)
        self.assertEqual(self.client.post(reverse('workout_template_copy', args=[theirs.pk])).status_code, 404)
        self.assertNotContains(self.client.get(reverse('workout_templates')), 'Private plan')

    def test_delete_asks_first_and_keeps_history(self):
        template = WorkoutTemplate.objects.create(owner=self.user, name='Temp')
        TemplateExercise.objects.create(template=template, exercise=catalog('Push-Up'))
        session, _ = self.start(template)
        url = reverse('workout_template_delete', args=[template.pk])
        self.assertContains(self.client.post(url), 'Workouts you logged from it stay in your history.')
        self.client.post(url, {'confirmed': 'yes'})
        self.assertFalse(WorkoutTemplate.objects.filter(pk=template.pk).exists())
        session.refresh_from_db()
        self.assertIsNone(session.template)


class PlanProgressPageTests(WorkoutTestBase):
    """D-9 scenario: Next plan reflects progress, shown on This Week."""

    def test_this_week_shows_a_level_up_for_mastered_exercises(self):
        self.client.get(reverse('this_week'))  # creates this week's plan
        plan = WeeklyPlan.objects.get(user=self.user)
        trained = next(day for day in plan.data['days'] if day['exercises'])
        exercise = trained['exercises'][0]
        _low, high, unit = __import__('workouts.services', fromlist=['parse_target']).parse_target(exercise['reps'])
        today = timezone.localdate()
        last_week = timezone.now() - timedelta(days=today.weekday() + 3)
        sets = [(Decimal('50'), high, high, True)] * int(exercise['sets'])
        log_workout(self.user, catalog(exercise['name']), sets, started_at=last_week)
        page = self.client.get(reverse('this_week'))
        self.assertContains(page, 'Level up')
        self.assertContains(page, 'last week')


class NameRaceTests(WorkoutTestBase):
    """Regression (PR #72 review): two requests can both pass the name check before either writes. The unique index
    refuses the second, which must come back as the usual form error (or the next free name), never a 500.

    The race is simulated by letting the check pass while a row with the name already exists."""

    def lose_the_race(self):
        return mock.patch('workouts.services.name_taken', return_value=False)

    def test_creating_an_exercise(self):
        Exercise.objects.create(owner=self.user, name='Sled Push', category='legs')
        with self.lose_the_race():
            response = self.client.post(
                reverse('exercise_create'),
                {'name': 'sled push', 'category': 'legs', 'equipment': 'none', 'tracking': 'reps'},
            )
        self.assertContains(response, 'You already have an exercise with this name.')
        self.assertEqual(Exercise.objects.filter(owner=self.user).count(), 1)

    def test_renaming_an_exercise(self):
        Exercise.objects.create(owner=self.user, name='Sled Push', category='legs')
        other = Exercise.objects.create(owner=self.user, name='Sled Drag', category='legs')
        with self.lose_the_race():
            response = self.client.post(
                reverse('exercise_edit', args=[other.pk]),
                {'name': 'Sled Push', 'category': 'legs', 'equipment': 'none', 'tracking': 'reps'},
            )
        self.assertContains(response, 'You already have an exercise with this name.')
        other.refresh_from_db()
        self.assertEqual(other.name, 'Sled Drag')

    def test_creating_and_renaming_a_template(self):
        WorkoutTemplate.objects.create(owner=self.user, name='Upper')
        lower = WorkoutTemplate.objects.create(owner=self.user, name='Lower')
        with self.lose_the_race():
            created = self.client.post(reverse('workout_template_create'), {'name': 'upper'})
            renamed = self.client.post(
                reverse('workout_template', args=[lower.pk]), {'name': 'Upper', 'description': ''}
            )
        self.assertContains(created, 'You already have a template with this name.')
        self.assertContains(renamed, 'You already have a template with this name.')
        lower.refresh_from_db()
        self.assertEqual(lower.name, 'Lower')
        self.assertEqual(WorkoutTemplate.objects.filter(owner=self.user).count(), 2)

    def test_copies_and_saved_workouts_take_the_next_free_name(self):
        push = WorkoutTemplate.objects.get(owner__isnull=True, name='Push Day')
        WorkoutTemplate.objects.create(owner=self.user, name='Push Day')
        # The first pick collides (as if another request just took it); the retry finds a free name.
        with mock.patch('workouts.services.unique_template_name', side_effect=['Push Day', 'Push Day (2)']):
            response = self.client.post(reverse('workout_template_copy', args=[push.pk]))
        copy = WorkoutTemplate.objects.get(owner=self.user, name='Push Day (2)')
        self.assertRedirects(response, reverse('workout_template', args=[copy.pk]))
        self.assertEqual(copy.items.count(), push.items.count())

        session = log_workout(self.user, catalog('Push-Up'), [(None, 10, None, True)])
        with mock.patch('workouts.services.unique_template_name', return_value='Push Day'):
            response = self.client.post(
                reverse('workout_save_template', args=[session.pk]), {'name': 'Push Day'}, follow=True
            )
        self.assertContains(response, 'That name was just taken. Please try again.')
        self.assertEqual(WorkoutTemplate.objects.filter(owner=self.user).count(), 2)


class TrackingAndTargetLimitTests(WorkoutTestBase):
    """Regressions (PR #72 review)."""

    def test_tracking_is_locked_once_an_exercise_is_in_your_history(self):
        mine = Exercise.objects.create(owner=self.user, name='Wall Sit', category='legs', tracking='reps')
        data = {'name': 'Wall Squat Hold', 'category': 'legs', 'equipment': 'none', 'tracking': 'time'}
        log_workout(self.user, mine, [(None, 20, None, True)])

        page = self.client.get(reverse('exercise_edit', args=[mine.pk]))
        self.assertContains(page, 'is in your workout history')
        self.assertRegex(page.content.decode(), r'<select name="tracking"[^>]*disabled')
        self.client.post(reverse('exercise_edit', args=[mine.pk]), data)

        mine.refresh_from_db()
        self.assertEqual((mine.name, mine.tracking), ('Wall Squat Hold', 'reps'))  # renamed, mode kept

    def test_tracking_can_change_before_it_is_logged(self):
        mine = Exercise.objects.create(owner=self.user, name='Wall Sit', category='legs', tracking='reps')
        self.client.post(
            reverse('exercise_edit', args=[mine.pk]),
            {'name': 'Wall Sit', 'category': 'legs', 'equipment': 'none', 'tracking': 'time'},
        )
        mine.refresh_from_db()
        self.assertEqual(mine.tracking, 'time')

    def test_template_targets_follow_the_exercise(self):
        template = WorkoutTemplate.objects.create(owner=self.user, name='Limits')
        push_up = TemplateExercise.objects.create(template=template, exercise=catalog('Push-Up'), position=0)
        plank = TemplateExercise.objects.create(
            template=template, exercise=catalog('Power Point Plank'), position=1, target_reps=30
        )

        def post(item, reps):
            data = {f'item-{item.pk}-target_sets': '3', f'item-{item.pk}-target_reps': str(reps)}
            return self.client.post(reverse('workout_template_item', args=[item.pk]), data, follow=True)

        self.assertContains(post(push_up, 501), 'reps 1 to 500')
        post(push_up, 500)
        self.assertContains(post(plank, 14401), 'seconds 1 to 14,400')
        post(plank, 600)
        push_up.refresh_from_db()
        plank.refresh_from_db()
        self.assertEqual((push_up.target_reps, plank.target_reps), (500, 600))
        page = self.client.get(reverse('workout_template', args=[template.pk])).content.decode()
        self.assertRegex(page, rf'name="item-{push_up.pk}-target_reps"[^>]*max="500"')
        self.assertRegex(page, rf'name="item-{plank.pk}-target_reps"[^>]*max="14400"')
