"""Tests for user story D-2: the onboarding wizard, profile settings, the dashboard, and the login redirect.

The Gherkin scenarios for this story are in features/onboarding.feature.
"""

from decimal import Decimal
from io import StringIO
from typing import Any

from django.contrib.auth.models import User
from django.core.management import call_command
from django.test import Client, TestCase
from django.urls import reverse

from .forms import OnboardingForm, ProfileSettingsForm
from .models import UserProfile
from .onboarding import SESSION_KEY, STEPS

PASSWORD = 'Correct-Horse-9'

# What a user types into the questionnaire (form POST data).
VALID_ANSWERS = {
    'goal': 'build_muscle',
    'height_inches': '70',
    'weight': '180.5',
    'experience_level': 'intermediate',
    'weekly_food_budget': '85.50',
    'planned_meals': ['breakfast', 'dinner'],
    'equipment': ['dumbbells', 'bands'],
}

# The same answers, step by step, as the wizard asks for them (height in feet and inches).
STEP_ANSWERS: dict[str, dict[str, Any]] = {
    'goal': {'goal': 'build_muscle'},
    'body': {'height_feet': '5', 'height_extra_inches': '10', 'weight': '180.5'},
    'experience': {'experience_level': 'intermediate'},
    'equipment': {'equipment': ['dumbbells', 'bands']},
    'food': {'weekly_food_budget': '85.50', 'planned_meals': ['breakfast', 'dinner']},
}

# The message each required field shows when left blank.
REQUIRED_MESSAGES = {
    'goal': 'Your goal is required.',
    'height_inches': 'Your height is required.',
    'weight': 'Your weight is required.',
    'experience_level': 'Your experience level is required.',
    'weekly_food_budget': 'Weekly food budget is required.',
    'planned_meals': 'Choose at least one meal to plan.',
    'equipment': 'Select at least one option for available equipment.',
}

# Model values for a user who has already finished onboarding.
COMPLETED_ANSWERS = {
    'goal': 'build_muscle',
    'height_inches': 70,
    'weight': Decimal('180.50'),
    'experience_level': 'intermediate',
    'weekly_food_budget': Decimal('85.50'),
    'planned_meals': ['breakfast', 'lunch', 'dinner'],
    'equipment': ['dumbbells'],
}


class OnboardingTestBase(TestCase):
    def make_user(self, username='alice', completed=False, with_profile=True, **profile_fields):
        user = User.objects.create_user(
            username=username,
            email=f'{username}@example.com',
            password=PASSWORD,
        )
        if with_profile:
            UserProfile.objects.create(user=user, onboarding_completed=completed, **profile_fields)
        return user

    def make_completed_user(self, username='alice', **overrides):
        return self.make_user(username, completed=True, **{**COMPLETED_ANSWERS, **overrides})

    def log_in_as(self, user):
        self.client.force_login(user)

    def step_url(self, slug):
        return reverse('onboarding_step', args=[slug])

    def answer_steps(self, answers=None, until=None):
        """Answer the wizard's steps in order (all of them, or up to and not including `until`)."""
        for slug, data in (answers or STEP_ANSWERS).items():
            if slug == until:
                break
            response = self.client.post(self.step_url(slug), data)
            self.assertEqual(response.status_code, 302, f'step {slug} was not accepted')

    def finish(self, follow=False):
        return self.client.post(reverse('onboarding_review'), follow=follow)

    def log_in_through_form(self, username, next_url=None):
        data = {'username': username, 'password': PASSWORD}
        if next_url:
            data['next'] = next_url
        return self.client.post(reverse('login'), data)


class WizardFlowTests(OnboardingTestBase):
    """Scenario: Complete onboarding, one question per screen."""

    def test_entry_sends_a_new_user_to_the_first_question(self):
        self.log_in_as(self.make_user())
        self.assertRedirects(self.client.get(reverse('onboarding')), self.step_url('goal'))

    def test_each_step_leads_to_the_next_then_to_the_review(self):
        self.log_in_as(self.make_user())
        slugs = [step.slug for step in STEPS]
        for index, slug in enumerate(slugs):
            response = self.client.post(self.step_url(slug), STEP_ANSWERS[slug])
            expected = self.step_url(slugs[index + 1]) if index + 1 < len(slugs) else reverse('onboarding_review')
            self.assertRedirects(response, expected, fetch_redirect_response=False)

    def test_steps_show_progress_in_words_and_a_unique_title(self):
        self.log_in_as(self.make_user())
        titles = set()
        for number, step in enumerate(STEPS, start=1):
            response = self.client.get(self.step_url(step.slug))
            self.assertContains(response, f'Step {number} of {len(STEPS)}')
            self.assertContains(response, 'aria-current="step"')
            titles.add(response.context['step'].nav_label)
            self.client.post(self.step_url(step.slug), STEP_ANSWERS[step.slug])
        self.assertEqual(len(titles), len(STEPS))

    def test_answers_stay_in_the_session_until_finish(self):
        user = self.make_user()
        self.log_in_as(user)

        self.answer_steps()

        profile = UserProfile.objects.get(user=user)
        self.assertFalse(profile.onboarding_completed)
        self.assertEqual(profile.goal, '')
        self.assertIsNone(profile.weekly_food_budget)
        self.assertEqual(self.client.session[SESSION_KEY]['answers']['height_inches'], '70')

    def test_finishing_saves_every_answer_and_marks_onboarding_complete(self):
        user = self.make_user()
        self.log_in_as(user)
        self.answer_steps()

        response = self.finish()

        self.assertRedirects(response, reverse('dashboard'), fetch_redirect_response=False)
        profile = UserProfile.objects.get(user=user)
        self.assertTrue(profile.onboarding_completed)
        self.assertEqual(profile.goal, 'build_muscle')
        self.assertEqual(profile.height_inches, 70)
        self.assertEqual(profile.weight, Decimal('180.50'))
        self.assertEqual(profile.experience_level, 'intermediate')
        self.assertEqual(profile.weekly_food_budget, Decimal('85.50'))
        self.assertCountEqual(profile.equipment, ['dumbbells', 'bands'])
        self.assertEqual(profile.planned_meals, ['breakfast', 'dinner'])
        self.assertNotIn(SESSION_KEY, self.client.session)

    def test_user_ends_up_on_dashboard_showing_their_values(self):
        self.log_in_as(self.make_user())
        self.answer_steps()

        response = self.finish(follow=True)

        self.assertRedirects(response, reverse('dashboard'))
        self.assertContains(response, 'all set!')
        self.assertContains(response, 'Your profile summary')
        for text in ('Build muscle', '70 in', '180.5', 'Intermediate', '$85.50', 'Dumbbells', 'Resistance bands'):
            self.assertContains(response, text)
        self.assertContains(response, 'Breakfast, Dinner')

    def test_review_lists_every_answer_with_a_link_to_change_it(self):
        self.log_in_as(self.make_user())
        self.answer_steps()

        response = self.client.get(reverse('onboarding_review'))

        for text in ('Build muscle', '5 ft 10 in', '180.5 lb', 'Intermediate', 'Dumbbells', '$85.50 a week'):
            self.assertContains(response, text)
        for step in STEPS:
            self.assertContains(response, f'href="{self.step_url(step.slug)}"')

    def test_going_back_shows_the_earlier_answer(self):
        self.log_in_as(self.make_user())
        self.answer_steps()

        body = self.client.get(self.step_url('body'))
        goal = self.client.get(self.step_url('goal'))

        self.assertContains(body, 'name="height_feet" value="5"')
        self.assertContains(body, 'name="height_extra_inches" value="10"')
        self.assertRegex(goal.content.decode(), r'value="build_muscle"[^>]*checked')

    def test_changing_an_answer_from_the_review_keeps_the_others(self):
        user = self.make_user()
        self.log_in_as(user)
        self.answer_steps()

        response = self.client.post(self.step_url('goal'), {'goal': 'endurance'})
        self.assertRedirects(response, reverse('onboarding_review'), fetch_redirect_response=False)
        self.finish()

        profile = UserProfile.objects.get(user=user)
        self.assertEqual(profile.goal, 'endurance')
        self.assertEqual(profile.experience_level, 'intermediate')

    def test_steps_cannot_be_skipped(self):
        self.log_in_as(self.make_user())
        self.answer_steps(until='experience')

        for slug in ('equipment', 'food'):
            with self.subTest(step=slug):
                self.assertRedirects(self.client.get(self.step_url(slug)), self.step_url('experience'))
        self.assertRedirects(self.client.get(reverse('onboarding_review')), self.step_url('experience'))
        # A POST to a later step is refused the same way and saves nothing.
        self.client.post(self.step_url('food'), STEP_ANSWERS['food'])
        self.assertNotIn('weekly_food_budget', self.client.session[SESSION_KEY]['answers'])

    def test_unknown_step_is_404(self):
        self.log_in_as(self.make_user())
        self.assertEqual(self.client.get(self.step_url('favourite-colour')).status_code, 404)

    def test_zero_budget_is_accepted(self):
        user = self.make_user()
        self.log_in_as(user)
        self.answer_steps({**STEP_ANSWERS, 'food': {**STEP_ANSWERS['food'], 'weekly_food_budget': '0'}})
        self.finish()
        self.assertEqual(UserProfile.objects.get(user=user).weekly_food_budget, Decimal('0'))

    def test_height_and_weight_limits_are_inclusive(self):
        for feet, inches, weight, total in (('8', '0', '50', 96), ('3', '0', '700', 36)):
            with self.subTest(feet=feet, inches=inches):
                self.client.logout()
                user = self.make_user(f'limits{feet}')
                self.log_in_as(user)
                body = {'height_feet': feet, 'height_extra_inches': inches, 'weight': weight}
                self.answer_steps({**STEP_ANSWERS, 'body': body})
                self.finish()
                profile = UserProfile.objects.get(user=user)
                self.assertEqual(profile.height_inches, total)
                self.assertEqual(profile.weight, Decimal(weight))

    def test_inches_are_optional(self):
        self.log_in_as(self.make_user())
        self.client.post(self.step_url('goal'), STEP_ANSWERS['goal'])
        response = self.client.post(self.step_url('body'), {'height_feet': '6', 'weight': '200'})
        self.assertRedirects(response, self.step_url('experience'), fetch_redirect_response=False)
        self.assertEqual(self.client.session[SESSION_KEY]['answers']['height_inches'], '72')

    def test_meals_start_all_ticked_on_the_food_step(self):
        self.log_in_as(self.make_user())
        self.answer_steps(until='food')
        page = self.client.get(self.step_url('food')).content.decode()
        for key in ('breakfast', 'lunch', 'dinner'):
            self.assertRegex(page, rf'type="checkbox" name="planned_meals" value="{key}"[^>]*checked')

    def test_a_malformed_draft_never_breaks_the_review_page(self):
        # Regression (PR #71 review): the review page converted session values with int() and Decimal() before
        # validating them, so a malformed draft raised a 500 on GET.
        cases = [
            ('height_inches', 'tall', 'body'),
            ('weekly_food_budget', 'lots', 'food'),
            ('equipment', 'dumbbells', 'equipment'),  # a string where a list belongs
            ('goal', ['build_muscle'], 'goal'),  # a list where a string belongs
        ]
        for field, bad_value, step in cases:
            with self.subTest(field=field):
                self.client.logout()
                user = self.make_user(f'tamper-{field}')
                self.log_in_as(user)
                self.answer_steps()
                session = self.client.session
                draft = session[SESSION_KEY]
                draft['answers'][field] = bad_value
                session[SESSION_KEY] = draft
                session.save()

                response = self.client.get(reverse('onboarding_review'), follow=True)

                self.assertRedirects(response, self.step_url(step))
                self.assertContains(response, 'Please answer this question again.')
                self.assertNotIn(field, self.client.session[SESSION_KEY]['answers'])
                self.assertFalse(UserProfile.objects.get(user=user).onboarding_completed)

    def test_a_malformed_draft_never_breaks_a_step_page(self):
        # Regression (PR #71 review): opening a step converted the saved height with int() and raised a 500.
        for bad_height in ('tall', '', '-5', ['70'], None):
            with self.subTest(height=bad_height):
                self.client.logout()
                user = self.make_user(f'step-{len(str(bad_height))}-{type(bad_height).__name__}')
                self.log_in_as(user)
                self.answer_steps()
                session = self.client.session
                draft = session[SESSION_KEY]
                draft['answers']['height_inches'] = bad_height
                session[SESSION_KEY] = draft
                session.save()

                # Never an error: a step either shows, or (when the bad value leaves the height unanswered) sends the
                # user back to the "About you" question.
                for step in STEPS:
                    self.assertIn(self.client.get(self.step_url(step.slug)).status_code, (200, 302), step.slug)
                response = self.client.get(self.step_url('body'))
                self.assertEqual(response.status_code, 200)
                body = response.content.decode()
                self.assertNotRegex(body, r'name="height_feet"[^>]*value=')
                # Answering the step again repairs the draft.
                self.client.post(self.step_url('body'), STEP_ANSWERS['body'])
                self.assertEqual(self.client.session[SESSION_KEY]['answers']['height_inches'], '70')

    def test_a_tampered_session_is_sent_back_to_the_broken_question(self):
        user = self.make_user()
        self.log_in_as(user)
        self.answer_steps()
        session = self.client.session
        draft = session[SESSION_KEY]
        draft['answers']['goal'] = 'fly'
        session[SESSION_KEY] = draft
        session.save()

        response = self.finish(follow=True)

        self.assertRedirects(response, self.step_url('goal'))
        self.assertContains(response, 'Please answer this question again.')
        self.assertFalse(UserProfile.objects.get(user=user).onboarding_completed)


class MissingAnswerTests(OnboardingTestBase):
    """Scenario: Missing required answer."""

    def test_missing_budget_shows_message_and_keeps_other_answers(self):
        user = self.make_user()
        self.log_in_as(user)
        self.answer_steps(until='food')

        response = self.client.post(self.step_url('food'), {**STEP_ANSWERS['food'], 'weekly_food_budget': ''})

        self.assertEqual(response.status_code, 200)  # re-rendered, not redirected
        self.assertContains(response, 'Weekly food budget is required.')
        self.assertContains(response, 'aria-invalid="true"')
        # An announced summary links to the field, so screen-reader users hear why the step didn't advance (PR #71).
        self.assertContains(response, '<div class="alert alert--error" role="alert">')
        self.assertContains(response, 'One answer needs fixing:')
        self.assertContains(response, '<a href="#id_weekly_food_budget">Weekly food budget ($)</a>')
        # The meals on this screen and every earlier answer are still filled in.
        self.assertCountEqual(response.context['form']['planned_meals'].value(), ['breakfast', 'dinner'])
        answers = self.client.session[SESSION_KEY]['answers']
        self.assertEqual(answers['goal'], 'build_muscle')
        self.assertEqual(answers['experience_level'], 'intermediate')
        self.assertEqual(answers['height_inches'], '70')
        self.assertEqual(answers['weight'], '180.5')
        self.assertCountEqual(answers['equipment'], ['dumbbells', 'bands'])
        # Nothing was saved.
        profile = UserProfile.objects.get(user=user)
        self.assertFalse(profile.onboarding_completed)
        self.assertIsNone(profile.weekly_food_budget)

    def test_each_required_field_is_enforced_with_its_own_message(self):
        user = self.make_user()
        self.log_in_as(user)
        self.answer_steps()  # every step reachable
        for field, message in REQUIRED_MESSAGES.items():
            with self.subTest(field=field):
                slug = next(step.slug for step in STEPS if field in step.fields)
                name = 'height_feet' if field == 'height_inches' else field
                blank = [] if field in ('equipment', 'planned_meals') else ''
                response = self.client.post(self.step_url(slug), {**STEP_ANSWERS[slug], name: blank})

                self.assertEqual(response.status_code, 200)
                self.assertIn(name, response.context['form'].errors)
                self.assertContains(response, message)
                self.assertFalse(UserProfile.objects.get(user=user).onboarding_completed)

    def test_invalid_step_values_are_rejected(self):
        self.log_in_as(self.make_user())
        invalid = [
            ('goal', 'goal', 'fly'),
            ('experience', 'experience_level', 'wizard'),
            ('body', 'height_feet', 'tall'),
            ('body', 'height_feet', '-5'),
            ('body', 'height_feet', '2'),
            ('body', 'height_feet', '9'),
            ('body', 'height_extra_inches', '12'),
            ('body', 'weight', 'heavy'),
            ('body', 'weight', '49.99'),
            ('body', 'weight', '700.01'),
            ('food', 'weekly_food_budget', 'lots'),
            ('food', 'weekly_food_budget', '-1'),
            ('food', 'planned_meals', ['brunch']),
            ('equipment', 'equipment', ['jetpack']),
            ('equipment', 'equipment', ['none', 'dumbbells']),
        ]
        self.answer_steps()  # every step reachable
        for slug, field, value in invalid:
            with self.subTest(field=field, value=value):
                response = self.client.post(self.step_url(slug), {**STEP_ANSWERS[slug], field: value})
                self.assertEqual(response.status_code, 200)
                self.assertIn(field, response.context['form'].errors)

    def test_a_height_over_eight_feet_is_refused_in_words(self):
        self.log_in_as(self.make_user())
        self.answer_steps(until='body')
        response = self.client.post(
            self.step_url('body'), {'height_feet': '8', 'height_extra_inches': '1', 'weight': '200'}
        )
        self.assertContains(response, 'Enter a height between 3 ft and 8 ft.')


class OnboardingFormTests(TestCase):
    """The full questionnaire, which checks every answer again before the profile is saved."""

    def test_valid_answers_pass(self):
        self.assertTrue(OnboardingForm(VALID_ANSWERS).is_valid())

    def test_invalid_values_are_rejected(self):
        invalid_values = [
            ('goal', 'fly'),
            ('experience_level', 'wizard'),
            ('height_inches', 'tall'),
            ('height_inches', '-5'),
            ('height_inches', '0'),
            ('height_inches', '35'),
            ('height_inches', '97'),
            ('weight', 'heavy'),
            ('weight', '-5'),
            ('weight', '0'),
            ('weight', '49.99'),
            ('weight', '700.01'),
            ('weekly_food_budget', 'lots'),
            ('weekly_food_budget', '-1'),
            ('planned_meals', ['brunch']),
            ('equipment', ['jetpack']),
            ('equipment', ['none', 'dumbbells']),
        ]
        for field, value in invalid_values:
            with self.subTest(field=field, value=value):
                form = OnboardingForm({**VALID_ANSWERS, field: value})
                self.assertFalse(form.is_valid())
                self.assertIn(field, form.errors)

    def test_every_answer_is_required(self):
        for field, message in REQUIRED_MESSAGES.items():
            with self.subTest(field=field):
                blank = [] if field in ('equipment', 'planned_meals') else ''
                form = OnboardingForm({**VALID_ANSWERS, field: blank})
                self.assertEqual(form.errors[field], [message])


class AccessGuardTests(OnboardingTestBase):
    def test_anonymous_users_are_sent_to_login(self):
        for url in (
            reverse('onboarding'),
            reverse('onboarding_step', args=['goal']),
            reverse('onboarding_review'),
            reverse('dashboard'),
            reverse('edit_profile'),
        ):
            with self.subTest(url=url):
                response = self.client.get(url)
                self.assertRedirects(response, f'{reverse("login")}?next={url}', fetch_redirect_response=False)

    def test_anonymous_post_to_a_step_is_rejected_and_saves_nothing(self):
        self.make_user()

        response = self.client.post(self.step_url('goal'), STEP_ANSWERS['goal'])

        self.assertEqual(response.status_code, 302)
        self.assertNotIn(SESSION_KEY, self.client.session)
        self.assertFalse(UserProfile.objects.get(user__username='alice').onboarding_completed)

    def test_the_entry_only_accepts_get(self):
        self.log_in_as(self.make_user())
        self.assertEqual(self.client.post(reverse('onboarding'), VALID_ANSWERS).status_code, 405)

    def test_incomplete_user_is_sent_from_dashboard_to_onboarding(self):
        self.log_in_as(self.make_user())

        response = self.client.get(reverse('dashboard'))

        self.assertRedirects(response, reverse('onboarding'), fetch_redirect_response=False)

    def test_completed_user_is_sent_from_onboarding_to_dashboard(self):
        self.log_in_as(self.make_completed_user())

        for url in (reverse('onboarding'), self.step_url('goal'), reverse('onboarding_review')):
            with self.subTest(url=url):
                self.assertRedirects(self.client.get(url), reverse('dashboard'), fetch_redirect_response=False)

    def test_completed_user_cannot_overwrite_answers_by_posting(self):
        user = self.make_completed_user()
        self.log_in_as(user)

        self.client.post(self.step_url('goal'), {'goal': 'endurance'})
        self.finish()

        self.assertEqual(UserProfile.objects.get(user=user).goal, 'build_muscle')

    def test_user_without_a_profile_row_gets_one_and_is_sent_to_onboarding(self):
        user = self.make_user(with_profile=False)
        self.log_in_as(user)

        response = self.client.get(reverse('dashboard'))

        self.assertRedirects(response, reverse('onboarding'), fetch_redirect_response=False)
        self.assertFalse(UserProfile.objects.get(user=user).onboarding_completed)

    def test_dashboard_only_shows_the_signed_in_users_data(self):
        self.make_completed_user('alice', goal='lose_weight')
        self.make_completed_user('bob', goal='endurance')
        self.log_in_as(User.objects.get(username='alice'))

        response = self.client.get(reverse('dashboard'))

        self.assertContains(response, 'alice')
        self.assertContains(response, 'Lose weight')
        self.assertNotContains(response, 'Improve endurance')
        self.assertNotContains(response, 'bob')

    def test_dashboard_has_a_post_logout_form_and_logout_ends_the_session(self):
        self.log_in_as(self.make_completed_user())

        response = self.client.get(reverse('dashboard'))
        self.assertContains(response, f'action="{reverse("logout")}"')

        self.client.post(reverse('logout'))
        response = self.client.get(reverse('dashboard'))
        self.assertRedirects(
            response,
            f'{reverse("login")}?next={reverse("dashboard")}',
            fetch_redirect_response=False,
        )


class RedoOnboardingTests(OnboardingTestBase):
    """A user who finished can start the wizard again from their profile, and cancel it."""

    def test_profile_offers_redo_as_a_post_form(self):
        self.log_in_as(self.make_completed_user())
        response = self.client.get(reverse('user_profile'))
        self.assertContains(response, f'action="{reverse("onboarding_restart")}"')
        self.assertContains(response, 'Redo onboarding')

    def test_restart_only_accepts_post(self):
        self.log_in_as(self.make_completed_user())
        self.assertEqual(self.client.get(reverse('onboarding_restart')).status_code, 405)

    def test_restart_starts_with_no_answers_and_keeps_the_saved_settings(self):
        user = self.make_completed_user()
        self.log_in_as(user)

        response = self.client.post(reverse('onboarding_restart'))

        self.assertRedirects(response, self.step_url('goal'), fetch_redirect_response=False)
        self.assertEqual(self.client.session[SESSION_KEY], {'answers': {}, 'redo': True})
        page = self.client.get(self.step_url('goal'))
        self.assertContains(page, 'Redoing onboarding')
        self.assertNotRegex(page.content.decode(), r'value="build_muscle"[^>]*checked')
        profile = UserProfile.objects.get(user=user)
        self.assertTrue(profile.onboarding_completed)
        self.assertEqual(profile.goal, 'build_muscle')
        # The rest of the app keeps working with the saved settings meanwhile.
        self.assertEqual(self.client.get(reverse('dashboard')).status_code, 200)

    def test_finishing_a_redo_replaces_the_settings(self):
        user = self.make_completed_user()
        self.log_in_as(user)
        self.client.post(reverse('onboarding_restart'))
        self.answer_steps({**STEP_ANSWERS, 'goal': {'goal': 'lose_weight'}})

        response = self.finish(follow=True)

        self.assertContains(response, 'Your settings are updated.')
        profile = UserProfile.objects.get(user=user)
        self.assertEqual(profile.goal, 'lose_weight')
        self.assertEqual(profile.weekly_food_budget, Decimal('85.50'))
        self.assertTrue(profile.onboarding_completed)

    def test_cancelling_a_redo_changes_nothing(self):
        user = self.make_completed_user()
        self.log_in_as(user)
        self.client.post(reverse('onboarding_restart'))
        self.answer_steps(until='food')

        response = self.client.post(reverse('onboarding_cancel'), follow=True)

        self.assertRedirects(response, reverse('user_profile'))
        self.assertContains(response, 'Your settings are unchanged.')
        self.assertNotIn(SESSION_KEY, self.client.session)
        self.assertEqual(UserProfile.objects.get(user=user).goal, 'build_muscle')
        self.assertRedirects(
            self.client.get(self.step_url('goal')), reverse('dashboard'), fetch_redirect_response=False
        )

    def test_cancel_for_a_new_user_just_starts_over(self):
        self.log_in_as(self.make_user())
        self.answer_steps(until='body')
        response = self.client.post(reverse('onboarding_cancel'))
        self.assertRedirects(response, reverse('onboarding'), fetch_redirect_response=False)
        self.assertNotIn(SESSION_KEY, self.client.session)

    def test_restart_and_cancel_require_csrf(self):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.make_completed_user())
        self.assertEqual(client.post(reverse('onboarding_restart')).status_code, 403)
        self.assertEqual(client.post(reverse('onboarding_cancel')).status_code, 403)


class ProfileSettingsTests(OnboardingTestBase):
    """Users can change their onboarding answers directly from their profile."""

    SETTINGS = {
        'goal': 'endurance',
        'experience_level': 'advanced',
        'height_feet': '6',
        'height_extra_inches': '1',
        'weight': '190',
        'equipment': ['none'],
        'weekly_food_budget': '60',
        'planned_meals': ['lunch'],
    }

    def test_settings_page_shows_the_saved_answers(self):
        self.log_in_as(self.make_completed_user())

        response = self.client.get(reverse('edit_profile'))

        self.assertEqual(response.status_code, 200)
        page = response.content.decode()
        self.assertRegex(page, r'name="height_feet" value="5"')
        self.assertRegex(page, r'name="height_extra_inches" value="10"')
        self.assertRegex(page, r'value="build_muscle"[^>]*checked')
        self.assertRegex(page, r'value="dumbbells"[^>]*checked')

    def test_saving_updates_the_profile(self):
        user = self.make_completed_user()
        self.log_in_as(user)

        response = self.client.post(reverse('edit_profile'), self.SETTINGS, follow=True)

        self.assertRedirects(response, reverse('user_profile'))
        self.assertContains(response, 'Your settings are saved.')
        profile = UserProfile.objects.get(user=user)
        self.assertEqual(profile.goal, 'endurance')
        self.assertEqual(profile.experience_level, 'advanced')
        self.assertEqual(profile.height_inches, 73)
        self.assertEqual(profile.weight, Decimal('190'))
        self.assertEqual(profile.equipment, ['none'])
        self.assertEqual(profile.weekly_food_budget, Decimal('60'))
        self.assertEqual(profile.planned_meals, ['lunch'])
        self.assertTrue(profile.onboarding_completed)

    def test_invalid_answers_are_shown_and_nothing_is_saved(self):
        user = self.make_completed_user()
        self.log_in_as(user)

        response = self.client.post(
            reverse('edit_profile'),
            {'goal': 'fly', 'height_feet': '9', 'weight': '', 'equipment': ['none', 'bands']},
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'answers need fixing:')
        self.assertContains(response, 'role="alert"')
        self.assertContains(response, '<a href="#id_goal_0">Your goal</a>')
        for field in ('goal', 'height_feet', 'weight', 'equipment', 'experience_level', 'weekly_food_budget'):
            self.assertIn(field, response.context['form'].errors)
        self.assertEqual(UserProfile.objects.get(user=user).goal, 'build_muscle')

    def test_settings_need_onboarding_first(self):
        self.log_in_as(self.make_user())
        response = self.client.get(reverse('edit_profile'))
        self.assertRedirects(response, reverse('onboarding'), fetch_redirect_response=False)

    def test_settings_only_ever_change_the_signed_in_users_profile(self):
        alice = self.make_completed_user('alice')
        bob = self.make_completed_user('bob', goal='maintain')
        self.log_in_as(alice)

        # 'user' isn't a form field, so naming someone else's account is ignored.
        self.client.post(reverse('edit_profile'), {**self.SETTINGS, 'user': bob.pk})

        self.assertEqual(UserProfile.objects.get(user=alice).goal, 'endurance')
        self.assertEqual(UserProfile.objects.get(user=bob).goal, 'maintain')

    def test_form_asks_feet_and_inches_instead_of_total_inches(self):
        form = ProfileSettingsForm(instance=UserProfile(height_inches=70))
        self.assertNotIn('height_inches', form.fields)
        self.assertEqual((form.initial['height_feet'], form.initial['height_extra_inches']), (5, 10))

    def test_profile_and_dashboard_link_to_the_settings(self):
        self.log_in_as(self.make_completed_user())
        for page in ('user_profile', 'dashboard'):
            with self.subTest(page=page):
                self.assertContains(self.client.get(reverse(page)), f'href="{reverse("edit_profile")}"')


class LandingPageTests(TestCase):
    def test_visitors_see_the_introduction_and_a_sign_up_link(self):
        response = self.client.get(reverse('home'))
        self.assertContains(response, 'Train smarter. Eat better.')
        self.assertContains(response, f'href="{reverse("register")}"')
        self.assertContains(response, f'href="{reverse("login")}"')
        self.assertNotContains(response, 'Coming soon')
        self.assertContains(response, '<h1 id="hero-heading"', count=1)

    def test_signed_in_users_get_a_link_to_their_dashboard(self):
        user = User.objects.create_user('alice', 'alice@example.com', PASSWORD)
        self.client.force_login(user)
        response = self.client.get(reverse('home'))
        self.assertContains(response, f'href="{reverse("dashboard")}"')
        self.assertContains(response, 'Signed in as alice')
        self.assertNotContains(response, 'Get started free')


class LoginRedirectTests(OnboardingTestBase):
    """Scenario: Returning user skips onboarding, plus the redirect for everyone else."""

    def test_returning_user_logs_in_straight_to_dashboard(self):
        self.make_completed_user()

        response = self.log_in_through_form('alice')

        self.assertRedirects(response, reverse('dashboard'), fetch_redirect_response=False)

    def test_user_with_incomplete_onboarding_logs_in_to_onboarding(self):
        self.make_user()

        response = self.log_in_through_form('alice')

        self.assertRedirects(response, reverse('onboarding'), fetch_redirect_response=False)

    def test_logging_in_with_email_follows_the_same_redirect(self):
        self.make_user()

        response = self.log_in_through_form('alice@example.com')

        self.assertRedirects(response, reverse('onboarding'), fetch_redirect_response=False)

    def test_login_without_a_profile_row_does_not_crash_and_creates_one(self):
        user = self.make_user(with_profile=False)

        response = self.log_in_through_form('alice')

        self.assertRedirects(response, reverse('onboarding'), fetch_redirect_response=False)
        self.assertTrue(UserProfile.objects.filter(user=user).exists())

    def test_next_parameter_is_respected_for_a_completed_user(self):
        self.make_completed_user()

        response = self.log_in_through_form('alice', next_url=reverse('user_profile'))

        self.assertRedirects(response, reverse('user_profile'), fetch_redirect_response=False)

    def test_incomplete_onboarding_takes_priority_over_next(self):
        self.make_user()

        response = self.log_in_through_form('alice', next_url=reverse('user_profile'))

        self.assertRedirects(response, reverse('onboarding'), fetch_redirect_response=False)

    def test_logged_in_users_visiting_login_are_redirected_by_onboarding_status(self):
        cases = [
            (self.make_user('incomplete'), 'onboarding'),
            (self.make_completed_user('complete'), 'dashboard'),
        ]
        for user, destination in cases:
            with self.subTest(user=user.username):
                self.client.force_login(user)
                response = self.client.get(reverse('login'))
                self.assertRedirects(
                    response,
                    reverse(destination),
                    fetch_redirect_response=False,
                )


class RegistrationTests(OnboardingTestBase):
    def test_new_user_gets_a_profile_before_confirming_their_email(self):
        response = self.client.post(
            reverse('register'),
            {
                'username': 'newuser',
                'email': 'new@example.com',
                'password1': PASSWORD,
                'password2': PASSWORD,
            },
        )

        self.assertRedirects(response, reverse('verify_email_sent'), fetch_redirect_response=False)
        profile = UserProfile.objects.get(user__username='newuser')
        self.assertFalse(profile.onboarding_completed)


class UserProfileModelTests(TestCase):
    def test_equipment_labels_are_human_readable(self):
        user = User.objects.create_user('alice', password=PASSWORD)
        profile = UserProfile.objects.create(user=user, equipment=['dumbbells', 'none'])

        self.assertEqual(
            profile.equipment_labels(),
            ['Dumbbells', 'No equipment (bodyweight only)'],
        )

    def test_unknown_equipment_key_falls_back_to_the_key(self):
        user = User.objects.create_user('alice', password=PASSWORD)
        profile = UserProfile.objects.create(user=user, equipment=['mystery'])

        self.assertEqual(profile.equipment_labels(), ['mystery'])

    def test_new_profiles_start_with_onboarding_incomplete(self):
        user = User.objects.create_user('alice', password=PASSWORD)

        self.assertFalse(UserProfile.objects.create(user=user).onboarding_completed)


class MigrationTests(TestCase):
    def test_no_model_changes_are_missing_a_migration(self):
        out = StringIO()
        try:
            call_command('makemigrations', '--check', '--dry-run', stdout=out)
        except SystemExit:
            self.fail(f'Model changes are missing a migration:\n{out.getvalue()}')


class MealChoiceTests(TestCase):
    """The meal plan question is a group of checkboxes (story D-5)."""

    def test_meals_are_checkboxes_all_ticked_by_default(self):
        user = User.objects.create_user('meals', 'meals@example.com', PASSWORD)
        UserProfile.objects.create(user=user)
        self.client.force_login(user)
        for slug in ('goal', 'body', 'experience', 'equipment'):
            self.client.post(reverse('onboarding_step', args=[slug]), STEP_ANSWERS[slug])
        response = self.client.get(reverse('onboarding_step', args=['food']))
        for key in ('breakfast', 'lunch', 'dinner'):
            self.assertContains(response, f'type="checkbox" name="planned_meals" value="{key}"')
        self.assertContains(response, 'checked', count=3)

    def test_meal_keys_are_in_day_order_and_default_to_all_three(self):
        self.assertEqual(UserProfile(planned_meals=['dinner', 'breakfast']).meal_keys(), ['breakfast', 'dinner'])
        self.assertEqual(UserProfile(planned_meals=[]).meal_keys(), ['breakfast', 'lunch', 'dinner'])
        self.assertEqual(UserProfile(planned_meals=['lunch']).meal_labels(), ['Lunch'])
