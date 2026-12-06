"""Step definitions for features/progress_dashboard.feature (story D-10).

Step wording is unique to this feature (behave shares step text across all step files). "Progress" is the dashboard
page (/dashboard/), which the main navigation calls Dashboard.
"""

from datetime import datetime, time, timedelta
from decimal import Decimal

from behave import given, then, when
from django.contrib.auth import get_user_model
from django.urls import reverse
from django.utils import timezone

from core.models import UserProfile
from plans.models import WeeklyPlan
from workouts.models import Exercise, ExerciseSet, SessionExercise, WorkoutSession

User = get_user_model()

VALID_PASSWORD = '<M42HVb-;p(!2cve9!'
USERNAME = 'progressor'


def log_in_new_user(context):
    user = User.objects.create_user(USERNAME, 'progressor@example.com', VALID_PASSWORD)
    UserProfile.objects.create(
        user=user,
        onboarding_completed=True,
        goal='build_muscle',
        height_inches=70,
        weight=Decimal('180'),
        experience_level='intermediate',
        weekly_food_budget=Decimal('60'),
        equipment=['dumbbells'],
        planned_meals=['breakfast', 'lunch', 'dinner'],
    )
    context.user = user
    context.test.assertTrue(context.test.client.login(username=USERNAME, password=VALID_PASSWORD))


def log_workout(user, started_at, weight, reps):
    session = WorkoutSession.objects.create(
        user=user, name='Upper Body', started_at=started_at, finished_at=started_at + timedelta(minutes=40)
    )
    entry = SessionExercise.objects.create(
        session=session, exercise=Exercise.objects.get(owner__isnull=True, name='Dumbbell Bench Press')
    )
    ExerciseSet.objects.create(entry=entry, weight=weight, reps=reps, completed=True)


@given('I completed 3 of 4 planned workouts this week')
def step_three_of_four(context):
    log_in_new_user(context)
    today = timezone.localdate()
    monday = today - timedelta(days=today.weekday())
    days = [
        {
            'day': str(i),
            'name': 'Day',
            'exercises': [{'name': 'Push-Up', 'sets': 3, 'reps': '8-12'}] if i in (0, 1, 3, 4) else [],
        }
        for i in range(7)
    ]
    WeeklyPlan.objects.create(
        user=context.user, week_start=monday, data={'days': days, 'macros': {}, 'split': 'upper_lower'}
    )
    for minute in (1, 2, 3):  # three just after midnight today, so they're in this week whatever day it is
        started_at = timezone.make_aware(datetime.combine(today, time(0, minute)))
        log_workout(context.user, started_at, Decimal('40'), 10)


@given('I logged workouts in earlier weeks')
def step_earlier_weeks(context):
    for weeks_ago in (1, 2):
        log_workout(context.user, timezone.now() - timedelta(weeks=weeks_ago), Decimal('35'), 10)


@given('I have not logged any workouts')
def step_no_workouts(context):
    log_in_new_user(context)


@when('I open Progress')
def step_open_progress(context):
    context.response = context.test.client.get(reverse('dashboard'))
    context.test.assertEqual(context.response.status_code, 200)


@then('I see "{text}" for this week')
def step_see_week_text(context, text):
    context.test.assertContains(context.response, text)


@then('a weekly volume chart for my logged weeks')
def step_volume_chart(context):
    context.test.assertContains(context.response, 'Weekly volume')
    context.test.assertContains(context.response, 'This week: 1,200 pounds, 3 workouts')
    context.test.assertContains(context.response, ': 350 pounds, 1 workout')
    context.test.assertEqual(context.response.content.decode().count('class="chart__bar"'), 3)


@then('I see a prompt to complete my first workout')
def step_first_workout_prompt(context):
    context.test.assertContains(context.response, 'Complete your first workout')
    context.test.assertContains(context.response, 'Log your first workout')


@then("I see a card for each main feature: workouts, this week's plan, meal plan, grocery list, nutrition, and profile")
def step_feature_cards(context):
    for name in ('workouts', 'this_week', 'meal_plan', 'grocery_list', 'nutrition', 'user_profile'):
        context.test.assertContains(
            context.response, f'class="card card--interactive feature-card" href="{reverse(name)}"'
        )
