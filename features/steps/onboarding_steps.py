"""Step definitions for features/onboarding.feature

behave-django gives every scenario a fresh database and exposes `context.test`, a Django
TestCase instance. We use its test client (`context.test.client`) and its assertions.
"""

from decimal import Decimal

from behave import given, then, when
from django.contrib.auth import get_user_model
from django.urls import reverse

from core.models import UserProfile
from core.onboarding import SESSION_KEY

User = get_user_model()

# Meets AUTH_PASSWORD_VALIDATORS (10+ characters, not common, not numeric, not like the email).
VALID_PASSWORD = '<M42HVb-;p(!2cve9!'
USERNAME = 'onboarder'

# What the user answers on each screen of the wizard, in order.
STEP_ANSWERS = {
    'goal': {'goal': 'build_muscle'},
    'body': {'height_feet': '5', 'height_extra_inches': '10', 'weight': '180.5'},
    'experience': {'experience_level': 'intermediate'},
    'equipment': {'equipment': ['dumbbells', 'bands']},
    'food': {'weekly_food_budget': '85.50', 'planned_meals': ['breakfast', 'dinner']},
}

# What a user who finished onboarding earlier has saved.
SAVED_ANSWERS = {
    'goal': 'build_muscle',
    'height_inches': 70,
    'weight': Decimal('180.50'),
    'experience_level': 'intermediate',
    'weekly_food_budget': Decimal('85.50'),
    'planned_meals': ['breakfast', 'lunch', 'dinner'],
    'equipment': ['dumbbells'],
}


def create_user(context, completed):
    context.user = User.objects.create_user(USERNAME, 'onboarder@example.com', VALID_PASSWORD)
    answers = SAVED_ANSWERS if completed else {}
    UserProfile.objects.create(user=context.user, onboarding_completed=completed, **answers)


def log_in_directly(context):
    logged_in = context.test.client.login(username=USERNAME, password=VALID_PASSWORD)
    context.test.assertTrue(logged_in)


def answer(context, slug):
    response = context.test.client.post(reverse('onboarding_step', args=[slug]), STEP_ANSWERS[slug])
    context.test.assertEqual(response.status_code, 302, f'the {slug} answer was not accepted')


@given('I am logged in and have not completed onboarding')
def step_logged_in_not_onboarded(context):
    create_user(context, completed=False)
    log_in_directly(context)


@when(
    'I answer each question in turn: goal, height and weight, experience level, equipment, then food budget and meals'
)
def step_answer_each_question(context):
    for slug in STEP_ANSWERS:
        answer(context, slug)


@when('I finish from the review screen')
def step_finish(context):
    review = context.test.client.get(reverse('onboarding_review'))
    context.test.assertContains(review, '5 ft 10 in')
    # follow=True so the next steps see the page the user ends up on.
    context.response = context.test.client.post(reverse('onboarding_review'), follow=True)


@then('I see a profile summary showing those values')
def step_see_profile_summary(context):
    context.test.assertContains(context.response, 'Your profile summary')
    for text in (
        'Build muscle',
        '70 in',
        '180.5',
        'Intermediate',
        '$85.50',
        'Breakfast, Dinner',
        'Dumbbells',
        'Resistance bands',
    ):
        context.test.assertContains(context.response, text)


# "And I am taken to my dashboard" / "Then I am taken straight to my dashboard"
@then('I am taken to my dashboard')
@then('I am taken straight to my dashboard')
def step_taken_to_dashboard(context):
    context.test.assertRedirects(context.response, reverse('dashboard'))


# Scenario: Missing required answer ------------------------------------


@given('I am on the onboarding questionnaire')
def step_on_questionnaire(context):
    create_user(context, completed=False)
    log_in_directly(context)
    context.response = context.test.client.get(reverse('onboarding'), follow=True)
    context.test.assertEqual(context.response.status_code, 200)
    context.test.assertContains(context.response, 'Step 1 of 5')


@when('I reach the food question and continue without a weekly food budget')
def step_submit_without_budget(context):
    for slug in ('goal', 'body', 'experience', 'equipment'):
        answer(context, slug)
    answers = {**STEP_ANSWERS['food'], 'weekly_food_budget': ''}
    context.response = context.test.client.post(reverse('onboarding_step', args=['food']), answers)


@then('I see a message that the budget is required')
def step_budget_required_message(context):
    context.test.assertEqual(context.response.status_code, 200)  # re-shown, not redirected
    context.test.assertContains(context.response, 'Weekly food budget is required.')


@then('my other answers are still filled in')
def step_other_answers_kept(context):
    form = context.response.context['form']
    context.test.assertCountEqual(form['planned_meals'].value(), ['breakfast', 'dinner'])
    # Going back to earlier questions shows what was answered there.
    body = context.test.client.get(reverse('onboarding_step', args=['body']))
    context.test.assertContains(body, 'name="height_feet" value="5"')
    goal = context.test.client.get(reverse('onboarding_step', args=['goal'])).content.decode()
    context.test.assertRegex(goal, r'value="build_muscle"[^>]*checked')


# Scenario: Returning user skips onboarding ----------------------------


@given('I have already completed onboarding')
def step_already_onboarded(context):
    create_user(context, completed=True)


@when('I log in')
def step_log_in(context):
    context.response = context.test.client.post(
        reverse('login'),
        {'username': USERNAME, 'password': VALID_PASSWORD},
        follow=True,
    )


# Scenarios: change my answers / redo onboarding -------------------------


@given('I have already completed onboarding and I am logged in')
def step_onboarded_and_logged_in(context):
    create_user(context, completed=True)
    log_in_directly(context)


@when('I change my weekly food budget to 60 in my profile settings')
def step_change_budget(context):
    form = context.test.client.get(reverse('edit_profile')).context['form']
    data = {name: form[name].value() for name in form.fields}
    data = {name: value for name, value in data.items() if value is not None}
    data['weekly_food_budget'] = '60'
    context.response = context.test.client.post(reverse('edit_profile'), data, follow=True)


@then('my profile shows the new budget')
def step_profile_shows_budget(context):
    context.test.assertRedirects(context.response, reverse('user_profile'))
    context.test.assertContains(context.response, '$60.00')
    context.test.assertEqual(UserProfile.objects.get(user=context.user).weekly_food_budget, Decimal('60'))


@when('I choose to redo onboarding from my profile')
def step_redo(context):
    profile_page = context.test.client.get(reverse('user_profile'))
    context.test.assertContains(profile_page, 'Redo onboarding')
    context.response = context.test.client.post(reverse('onboarding_restart'), follow=True)


@then('I start again at the first question with no answers filled in')
def step_first_question_blank(context):
    context.test.assertRedirects(context.response, reverse('onboarding_step', args=['goal']))
    context.test.assertContains(context.response, 'Step 1 of 5')
    context.test.assertNotIn('checked', context.response.content.decode())
    context.test.assertEqual(context.test.client.session[SESSION_KEY]['answers'], {})


@then('my saved settings stay in place until I finish')
def step_settings_kept(context):
    profile = UserProfile.objects.get(user=context.user)
    context.test.assertTrue(profile.onboarding_completed)
    context.test.assertEqual(profile.goal, 'build_muscle')
    context.test.assertEqual(context.test.client.get(reverse('dashboard')).status_code, 200)
