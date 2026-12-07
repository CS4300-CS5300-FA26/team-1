"""Step definitions for features/workout_logging.feature (story D-9).

Step wording is unique to this feature (behave shares step text across all step files). Nothing calls the network:
the "unavailable" scenario makes every OpenAI and Spotify request fail, and the plan for the week is saved up front so
today always has exercises, whatever day the tests run.
"""

from datetime import timedelta
from decimal import Decimal
from unittest import mock
from urllib.error import URLError

from behave import given, then, when
from django.contrib.auth import get_user_model
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone

from core.models import UserProfile
from plans.models import WeeklyPlan
from workouts.models import Exercise, ExerciseSet, SessionExercise, WorkoutSession, WorkoutTemplate

User = get_user_model()

VALID_PASSWORD = '<M42HVb-;p(!2cve9!'

TODAY = {
    'name': 'Full Body A',
    'exercises': [
        {'name': 'Dumbbell Goblet Squat', 'sets': 2, 'reps': '8-12'},
        {'name': 'Push-Up', 'sets': 2, 'reps': '8-12'},
    ],
}
# What the user enters for each exercise: (weight or None, reps).
ENTERED = {'Dumbbell Goblet Squat': (Decimal('40'), 10), 'Push-Up': (None, 12)}


def make_lifter(context, username='lifter'):
    user = User.objects.create_user(username, f'{username}@example.com', VALID_PASSWORD)
    UserProfile.objects.create(
        user=user,
        onboarding_completed=True,
        goal='build_muscle',
        height_inches=70,
        weight=Decimal('180'),
        experience_level='beginner',
        weekly_food_budget=Decimal('60'),
        equipment=['dumbbells'],
        planned_meals=['breakfast', 'lunch', 'dinner'],
    )
    return user


def log_in(context, user):
    context.user = user
    context.test.assertTrue(context.test.client.login(username=user.username, password=VALID_PASSWORD))


def save_plan(user, day):
    today = timezone.localdate()
    days = [
        {'day': name, **day} for name in ('Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday', 'Sunday')
    ]
    WeeklyPlan.objects.create(
        user=user,
        week_start=today - timedelta(days=today.weekday()),
        data={
            'days': days,
            'macros': {'calories': 2400, 'protein': 160, 'carbs': 280, 'fat': 67},
            'split': 'full_body',
        },
    )


def logged_session(user, exercise_name, sets, started_at, name='Workout'):
    session = WorkoutSession.objects.create(
        user=user, name=name, started_at=started_at, finished_at=started_at + timedelta(minutes=50)
    )
    entry = SessionExercise.objects.create(
        session=session, exercise=Exercise.objects.get(owner__isnull=True, name=exercise_name)
    )
    for position, (weight, reps) in enumerate(sets):
        ExerciseSet.objects.create(entry=entry, position=position, weight=weight, reps=reps, completed=True)
    return session


# --- Log a workout ------------------------------------------------------------------------------


@given("I am a lifter on today's workout")
def step_on_todays_workout(context):
    user = make_lifter(context)
    save_plan(user, TODAY)
    log_in(context, user)
    context.response = context.test.client.get(reverse('workout'))
    context.test.assertContains(context.response, 'Log this workout')


@given('the AI trainer and Spotify are unavailable')
def step_services_down(context):
    # Switch both on, then make every request to them fail; logging must not need either.
    settings = override_settings(OPENAI_API_KEY='test-key-not-real')
    settings.enable()
    context.add_cleanup(settings.disable)
    for target in ('plans.ai_trainer.urlopen', 'spotify.client.urlopen'):
        patcher = mock.patch(target, side_effect=URLError('service unavailable'))
        patcher.start()
        context.add_cleanup(patcher.stop)


@when("I log today's workout, enter sets and reps for each exercise and tap Finish")
def step_log_and_finish(context):
    client = context.test.client
    response = client.post(reverse('workout_start_today'))
    session = WorkoutSession.objects.get(user=context.user, finished_at__isnull=True)
    context.test.assertRedirects(response, reverse('workout_session', args=[session.pk]))
    context.session = session
    for entry in session.entries.select_related('exercise'):
        weight, reps = ENTERED[entry.exercise.name]
        for exercise_set in entry.sets.all():
            data = {f'set-{exercise_set.pk}-reps': reps, f'set-{exercise_set.pk}-completed': 'on'}
            if weight is not None:
                data[f'set-{exercise_set.pk}-weight'] = weight
            saved = client.post(
                reverse('workout_update_set', args=[exercise_set.pk]), data, HTTP_ACCEPT='application/json'
            )
            context.test.assertTrue(saved.json()['ok'])
    context.response = client.post(reverse('workout_finish', args=[session.pk]), follow=True)


@then('the workout appears as completed in my history with the values I entered')
def step_in_history(context):
    context.test.assertContains(context.response, 'Workout saved: 2 exercises, 4 sets.')
    history = context.test.client.get(reverse('workout_history'))
    context.test.assertContains(history, 'Full Body A')
    context.test.assertContains(history, '2 exercises · 4 sets')
    detail = context.test.client.get(reverse('workout_session', args=[context.session.pk]))
    context.test.assertContains(detail, '40 lb × 10')
    context.test.assertContains(detail, '12 reps')
    context.session.refresh_from_db()
    context.test.assertIsNotNone(context.session.finished_at)


# --- Next plan reflects progress ----------------------------------------------------------------


@given('I completed all prescribed reps for an exercise last week')
def step_mastered_last_week(context):
    user = make_lifter(context)
    save_plan(user, TODAY)
    log_in(context, user)
    today = timezone.localdate()
    last_week = timezone.now() - timedelta(days=today.weekday() + 3)
    logged_session(user, 'Dumbbell Goblet Squat', [(Decimal('40'), 12), (Decimal('40'), 12)], last_week)


@when("I open this week's plan")
def step_open_this_week(context):
    context.response = context.test.client.get(reverse('this_week'))
    context.test.assertEqual(context.response.status_code, 200)


@then('that exercise shows a level-up suggestion with more weight')
def step_level_up(context):
    context.test.assertContains(context.response, 'Level up')
    context.test.assertContains(context.response, 'You hit every rep last week at 40 lb. Try 45 lb.')


# --- Templates and carried-over weights ---------------------------------------------------------


@given('I am a lifter who logged a Push Day last week with a 135 lb bench press')
def step_logged_push_day(context):
    user = make_lifter(context)
    log_in(context, user)
    logged_session(
        user, 'Barbell Bench Press', [(Decimal('135'), 8)] * 3, timezone.now() - timedelta(days=7), name='Push Day'
    )


@when('I start a workout from the Push Day template')
def step_start_push_day(context):
    hub = context.test.client.get(reverse('workouts'))
    context.test.assertContains(hub, 'Push Day')
    template = WorkoutTemplate.objects.get(owner__isnull=True, name='Push Day')
    context.response = context.test.client.post(reverse('workout_start'), {'template': template.pk}, follow=True)
    context.session = WorkoutSession.objects.get(user=context.user, finished_at__isnull=True)
    context.template = template


@then('the workout lists every Push Day exercise')
def step_lists_exercises(context):
    for item in context.template.items.select_related('exercise'):
        context.test.assertContains(context.response, item.exercise.name)


@then('my bench press sets start at 135 lb')
def step_bench_prefilled(context):
    entry = context.session.entries.get(exercise__name='Barbell Bench Press')
    context.test.assertEqual([s.weight for s in entry.sets.all()], [Decimal('135')] * 3)
    context.test.assertContains(context.response, '135 lb × 8')  # the "Previous" column


# --- Cancel ---------------------------------------------------------------------------------------


@given('I am a lifter with a workout in progress')
def step_workout_in_progress(context):
    log_in(context, make_lifter(context))
    context.test.client.post(reverse('workout_start'))
    context.session = WorkoutSession.objects.get(user=context.user, finished_at__isnull=True)


@when('I tap Cancel workout')
def step_tap_cancel(context):
    # The button's form posts without confirmed=yes; with JavaScript a dialog asks first instead.
    context.response = context.test.client.post(reverse('workout_cancel', args=[context.session.pk]))


@then('I am asked to make sure before anything is discarded')
def step_asked_to_confirm(context):
    context.test.assertContains(context.response, 'Cancel this workout?')
    context.test.assertContains(context.response, 'Discard workout')
    context.test.assertTrue(WorkoutSession.objects.filter(pk=context.session.pk).exists())


@when('I confirm that I want to discard it')
def step_confirm_discard(context):
    context.response = context.test.client.post(
        reverse('workout_cancel', args=[context.session.pk]), {'confirmed': 'yes'}, follow=True
    )


@then('the workout is gone and nothing from it is in my history')
def step_workout_gone(context):
    context.test.assertContains(context.response, 'Workout cancelled.')
    context.test.assertFalse(WorkoutSession.objects.filter(pk=context.session.pk).exists())
    context.test.assertContains(context.test.client.get(reverse('workout_history')), 'No workouts logged yet.')


# --- Privacy ----------------------------------------------------------------------------------------


@given('another user has logged a workout')
def step_other_user_logged(context):
    other = make_lifter(context, 'someoneelse')
    context.other_session = logged_session(
        other, 'Barbell Deadlift', [(Decimal('405'), 1)], timezone.now() - timedelta(days=1), name='Secret max day'
    )


@when('I open my workout history')
def step_open_history(context):
    context.response = context.test.client.get(reverse('workout_history'))


@then("I don't see the other user's workout")
def step_not_seen(context):
    context.test.assertNotContains(context.response, 'Secret max day')


@then("I can't open it by its address")
def step_not_by_address(context):
    response = context.test.client.get(reverse('workout_session', args=[context.other_session.pk]))
    context.test.assertEqual(response.status_code, 404)
