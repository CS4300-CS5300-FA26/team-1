"""Step definitions for features/exercise_catalog.feature (ADR-023). Step wording is unique to this feature."""

from decimal import Decimal
from types import SimpleNamespace

from behave import given, then, when
from django.contrib.auth import get_user_model
from django.urls import reverse

from core.models import UserProfile
from plans.generator import ROTATION_WEEKS, generate_plan
from workouts import services
from workouts.models import Exercise, TemplateExercise, WorkoutTemplate

User = get_user_model()

VALID_PASSWORD = '<M42HVb-;p(!2cve9!'


def make_lifter(context):
    user = User.objects.create_user('catalog-lifter', 'catalog-lifter@example.com', VALID_PASSWORD)
    UserProfile.objects.create(
        user=user,
        onboarding_completed=True,
        goal='build_muscle',
        height_inches=70,
        weight=Decimal('180'),
        experience_level='beginner',
        equipment=['dumbbells'],
    )
    return user


def log_in(context, user):
    context.user = user
    context.test.assertTrue(context.test.client.login(username=user.username, password=VALID_PASSWORD))


def catalog(name):
    return Exercise.objects.get(owner__isnull=True, is_active=True, name=name)


@given('I am a lifter browsing the exercise library')
def step_browsing(context):
    log_in(context, make_lifter(context))


@when('I search the library for "{query}" and open {name}')
def step_search_and_open(context, query, name):
    results = context.test.client.get(reverse('exercise_list'), {'q': query})
    exercise = catalog(name)
    url = reverse('exercise_detail', args=[exercise.pk])
    context.test.assertContains(results, f'href="{url}"')
    context.exercise = exercise
    context.response = context.test.client.get(url)


@then('I see its main muscle and numbered how-to steps')
def step_see_steps(context):
    context.test.assertContains(context.response, context.exercise.target.capitalize())
    context.test.assertContains(context.response, '<ol class="steps-list">', html=False)
    for step in context.exercise.steps:
        context.test.assertContains(context.response, step)


@when('I generate a {count:d}-exercise template for my chest and back with dumbbells')
def step_generate(context, count):
    context.response = context.test.client.post(
        reverse('workout_template_generate'),
        {
            'name': 'Chest and back',
            'targets': ['pectorals', 'upper back'],
            'equipment': ['dumbbells'],
            'count': count,
            'sets': 3,
            'reps': 10,
            'cardio_minutes': 20,
        },
    )


@then('I have a new template with {count:d} dumbbell exercises for chest and back')
def step_generated(context, count):
    template = WorkoutTemplate.objects.get(owner=context.user)
    context.test.assertRedirects(context.response, reverse('workout_template', args=[template.pk]))
    exercises = [item.exercise for item in template.items.select_related('exercise')]
    context.test.assertEqual(len(exercises), count)
    context.test.assertTrue(all(e.equipment == 'dumbbells' for e in exercises))
    context.test.assertEqual({e.target for e in exercises}, {'pectorals', 'upper back'})


@given('I am a lifter with my own template holding {name}')
def step_own_template(context, name):
    log_in(context, make_lifter(context))
    template = WorkoutTemplate.objects.create(owner=context.user, name='My push')
    context.item = TemplateExercise.objects.create(
        template=template, exercise=catalog(name), target_sets=4, target_reps=8
    )


@when('I replace {old} with {new} in my template')
def step_swap_item(context, old, new):
    url = reverse('workout_template_item_swap', args=[context.item.pk])
    context.test.assertContains(context.test.client.get(url), new)
    context.test.client.post(url, {'exercise': catalog(new).pk})


@then('the template holds {name} with the same sets and reps')
def step_template_holds(context, name):
    context.item.refresh_from_db()
    context.test.assertEqual(
        (context.item.exercise.name, context.item.target_sets, context.item.target_reps), (name, 4, 8)
    )


@given('I am a lifter with a workout in progress holding {name}')
def step_workout_holding(context, name):
    log_in(context, make_lifter(context))
    session, _ = services.start_session(context.user, 'Push')
    context.entry = services.add_exercise(session, catalog(name), target_sets=3, target_reps=8)


@when('I swap that exercise for {name}')
def step_swap_entry(context, name):
    context.test.client.post(reverse('workout_swap_exercise', args=[context.entry.pk]), {'exercise': catalog(name).pk})


@then('the workout holds {name} instead, with fresh sets to tick off')
def step_workout_holds(context, name):
    context.entry.refresh_from_db()
    context.test.assertEqual(context.entry.exercise.name, name)
    sets = list(context.entry.sets.all())
    context.test.assertEqual(len(sets), 3)
    context.test.assertTrue(all(not s.completed for s in sets))


@given('I am a lifter with dumbbells and a barbell')
def step_equipment(context):
    context.profile = SimpleNamespace(
        goal='build_muscle',
        experience_level='beginner',
        weight=180,
        height_inches=70,
        age=None,
        equipment=['dumbbells', 'barbell'],
    )


def _weeks(context, first):
    context.weeks = [generate_plan(context.profile, week=first + n) for n in range(2)]


@when('the plan generator builds the last week of one block and the first of the next')
def step_across_blocks(context):
    _weeks(context, ROTATION_WEEKS * 10 - 1)


@when('the plan generator builds two weeks in the same block')
def step_same_block(context):
    _weeks(context, ROTATION_WEEKS * 10)


@then('both weeks prescribe the same exercises')
def step_same(context):
    first, second = ([e['name'] for day in plan['days'] for e in day['exercises']] for plan in context.weeks)
    context.test.assertEqual(first, second)


@then('the second week uses different exercises from the catalog')
def step_different(context):
    def names(plan):
        return [exercise['name'] for day in plan['days'] for exercise in day['exercises']]

    first, second = (names(plan) for plan in context.weeks)
    context.test.assertNotEqual(first, second)
    in_catalog = set(Exercise.objects.filter(owner__isnull=True, is_active=True).values_list('name', flat=True))
    context.test.assertTrue(set(first + second) <= in_catalog)
