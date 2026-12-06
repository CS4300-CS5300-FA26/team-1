"""Tests for user story D-1 (user-auth): registration, login, and logout.

The Gherkin scenarios for this story are in features/user_auth.feature. The redirect to
the onboarding questionnaire after login is tested in core/test_onboarding.py.
"""

import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from unittest import mock, skipUnless

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.hashers import PBKDF2PasswordHasher
from django.core import mail
from django.db import IntegrityError, connection, transaction
from django.test import Client, TestCase, TransactionTestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from core.models import UserProfile

from .emails import ACCOUNT_EXISTS_SUBJECT, VERIFY_SUBJECT
from .forms import LoginForm, RegisterForm
from .models import ThrottleCounter
from .throttle import MEAL_PLAN_RUNNING_ALL, MEAL_PLAN_RUNNING_USER, REGISTER_TAKEN_IP, acquire, meal_plan_slot

User = get_user_model()
PASSWORD = 'Tr4ining-Plan-2026!'


class RegisterTests(TestCase):
    def register(self, username='sam', email='sam@example.com', password=PASSWORD, confirm=None):
        return self.client.post(
            reverse('register'),
            {
                'username': username,
                'email': email,
                'password1': password,
                'password2': password if confirm is None else confirm,
            },
        )

    def test_register_page_renders(self):
        response = self.client.get(reverse('register'))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Create your account')

    # Scenario: Successful registration
    def test_registration_creates_an_unconfirmed_account_and_emails_a_link(self):
        response = self.register()
        self.assertRedirects(response, reverse('verify_email_sent'))
        user = User.objects.get(username='sam')
        self.assertFalse(user.is_active)  # nobody logs in until the email is confirmed (ADR-018)
        self.assertNotIn('_auth_user_id', self.client.session)
        self.assertEqual([(m.to, m.subject) for m in mail.outbox], [(['sam@example.com'], VERIFY_SUBJECT)])
        self.assertIn('/accounts/verify/', mail.outbox[0].body)

    def test_password_is_hashed_not_stored_in_plain_text(self):
        self.register()
        user = User.objects.get(username='sam')
        self.assertNotEqual(user.password, PASSWORD)
        self.assertTrue(user.check_password(PASSWORD))

    def test_email_is_stored_lowercase_and_trimmed(self):
        self.register(email='  Sam@Example.COM ')
        self.assertEqual(User.objects.get(username='sam').email, 'sam@example.com')

    def test_a_link_that_cannot_be_sent_gets_the_usual_page_and_can_be_sent_again(self):
        with (
            mock.patch('accounts.emails.send_account_email', return_value=False),
            self.assertLogs('accounts.security', 'WARNING') as logs,
        ):
            response = self.register()
        self.assertRedirects(response, reverse('verify_email_sent'))
        self.assertIn('not sent', logs.output[0])
        self.assertNotIn('sam@example.com', logs.output[0])
        self.assertFalse(User.objects.get(username='sam').is_active)  # kept, so the link can be sent again
        self.client.post(reverse('resend_verification'), {'email': 'sam@example.com'})
        self.assertEqual([m.subject for m in mail.outbox], [VERIFY_SUBJECT])

    def test_registered_and_new_addresses_hash_a_password_the_same_number_of_times(self):
        # PR review (timing): a new sign-up hashes its password, which takes a noticeable time. A registered address
        # now does the same work, so the response time doesn't reveal that it has an account.
        User.objects.create_user('first', 'taken@example.com', PASSWORD)
        encode = PBKDF2PasswordHasher.encode
        counts = []
        for name, email in (('newcomer', 'new@example.com'), ('second', 'taken@example.com')):
            with mock.patch.object(PBKDF2PasswordHasher, 'encode', autospec=True, side_effect=encode) as spy:
                self.register(username=name, email=email)
            counts.append(spy.call_count)
        self.assertEqual(counts[0], counts[1])
        self.assertGreaterEqual(counts[0], 1)

    def test_a_used_up_recipient_limit_does_not_reveal_the_account(self):
        # PR review: "forgot password" only sends (and counts toward the per-address limit) for an address with an
        # account, so it could use up a registered address's limit. Sign-up then answered 503 for that address and the
        # normal page for an unknown one. It now answers the same way, sent or not.
        User.objects.create_user('first', 'taken@example.com', PASSWORD)
        for _ in range(settings.AUTH_THROTTLE['email_recipient'][0]):
            self.client.post(reverse('password_reset'), {'email': 'taken@example.com'})
        registered = self.register(username='second', email='taken@example.com')
        unknown = self.register(username='third', email='new@example.com')
        self.assertEqual((registered.status_code, registered['Location']), (unknown.status_code, unknown['Location']))
        self.assertEqual(self.client.get(registered['Location']).content, self.client.get(unknown['Location']).content)

    def test_logged_in_user_is_redirected_away(self):
        self.client.force_login(User.objects.create_user('ed', 'ed@example.com', PASSWORD))
        self.assertRedirects(self.client.get(reverse('register')), reverse('home'))

    # Scenario: Email already registered
    def test_a_registered_email_gets_the_same_page_and_its_owner_is_emailed(self):
        # The page must not reveal that the address has an account (security assessment F-3, ADR-018).
        User.objects.create_user('first', 'sam@example.com', PASSWORD)
        response = self.register(username='second', email='SAM@example.com')
        self.assertRedirects(response, reverse('verify_email_sent'))
        self.assertFalse(User.objects.filter(username='second').exists())
        self.assertNotIn('_auth_user_id', self.client.session)
        self.assertEqual([(m.to, m.subject) for m in mail.outbox], [(['sam@example.com'], ACCOUNT_EXISTS_SUBJECT)])
        self.assertIn(reverse('password_reset'), mail.outbox[0].body)

    def test_new_and_registered_emails_get_identical_pages(self):
        User.objects.create_user('first', 'taken@example.com', PASSWORD)
        pages = []
        for name, email in (('newcomer', 'new@example.com'), ('second', 'taken@example.com')):
            pages.append(self.client.get(self.register(username=name, email=email)['Location']).content)
        self.assertEqual(pages[0], pages[1])

    def test_database_rejects_duplicate_email_if_the_check_is_raced(self):
        # Two sign-ups racing past the "is this email in use" check: the unique index stops the second one, which is
        # then handled like any registered email.
        User.objects.create_user('first', 'sam@example.com', PASSWORD)
        with mock.patch('django.db.models.query.QuerySet.exists', return_value=False):
            response = self.register(username='second', email='SAM@example.com')
        self.assertRedirects(response, reverse('verify_email_sent'), fetch_redirect_response=False)
        self.assertFalse(User.objects.filter(username='second').exists())
        self.assertEqual([m.subject for m in mail.outbox], [ACCOUNT_EXISTS_SUBJECT])

    def test_username_race_is_reported_as_a_username_conflict_not_an_email_one(self):
        # Same username, different email, racing past the form's uniqueness check.
        User.objects.create_user('sam', 'first@example.com', PASSWORD)
        with mock.patch.object(RegisterForm, 'validate_unique', lambda self: None):
            response = self.register(username='sam', email='second@example.com')
        self.assertEqual(response.status_code, 200)
        self.assertFormError(response.context['form'], 'username', 'A user with that username already exists.')
        self.assertEqual(response.context['form'].errors.get('email'), None)
        self.assertNotIn('_auth_user_id', self.client.session)

    def test_database_enforces_unique_email_case_insensitively(self):
        User.objects.create_user('first', 'sam@example.com', PASSWORD)
        with self.assertRaises(IntegrityError), transaction.atomic():
            User.objects.create_user('second', 'SAM@Example.com', PASSWORD)

    def test_blank_emails_do_not_collide(self):
        User.objects.create_user('a', '', PASSWORD)
        User.objects.create_user('b', '', PASSWORD)

    # Email format (format only: we do not verify that the address is real)
    def test_invalid_email_rejected(self):
        bad_emails = [
            'not-an-email',
            'missing-at.example.com',
            '@example.com',
            'sam@',
            'sam@@example.com',
            'sam example@x.com',
        ]
        for email in bad_emails:
            with self.subTest(email=email):
                response = self.register(email=email)
                self.assertEqual(response.status_code, 200)
                self.assertTemplateUsed(response, 'accounts/register.html')
                self.assertFormError(response.context['form'], 'email', 'Enter a valid email address.')
                self.assertFalse(User.objects.exists())
                self.assertNotIn('_auth_user_id', self.client.session)

    def test_blank_email_rejected(self):
        response = self.register(email='')
        self.assertFormError(response.context['form'], 'email', 'This field is required.')
        self.assertFalse(User.objects.exists())

    def test_password_mismatch_rejected(self):
        self.assertEqual(self.register(confirm='something-else-entirely-1').status_code, 200)
        self.assertFalse(User.objects.exists())

    # Password requirements (AUTH_PASSWORD_VALIDATORS: 10+ characters, not common, not numeric)
    def test_nine_character_password_rejected(self):
        self.assertEqual(self.register(password='Abc!12345').status_code, 200)
        self.assertFalse(User.objects.exists())

    def test_common_password_rejected(self):
        self.assertEqual(self.register(password='password123').status_code, 200)
        self.assertFalse(User.objects.exists())

    def test_numeric_password_rejected(self):
        self.assertEqual(self.register(password='4815162342108').status_code, 200)
        self.assertFalse(User.objects.exists())

    def test_password_too_similar_to_email_rejected(self):
        self.register(username='tp', email='trainingplan@example.com', password='trainingplan@example.com')
        self.assertFalse(User.objects.exists())

    # Usernames may not look like emails (keeps "log in with email" unambiguous)
    def test_username_containing_at_sign_rejected(self):
        response = self.register(username='victim@example.com', email='attacker@example.com')
        self.assertEqual(response.status_code, 200)
        self.assertFalse(User.objects.exists())

    def test_register_post_requires_csrf_token(self):
        strict_client = Client(enforce_csrf_checks=True)
        response = strict_client.post(
            reverse('register'),
            {
                'username': 'sam',
                'email': 'sam@example.com',
                'password1': PASSWORD,
                'password2': PASSWORD,
            },
        )
        self.assertEqual(response.status_code, 403)
        self.assertFalse(User.objects.exists())


class LoginTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user('sam', 'sam@example.com', PASSWORD)
        # These tests are about logging in as a returning user, so onboarding is done.
        UserProfile.objects.create(user=self.user, onboarding_completed=True)

    def log_in(self, identifier='sam@example.com', password=PASSWORD, **extra):
        return self.client.post(reverse('login'), {'username': identifier, 'password': password, **extra})

    def test_login_page_renders(self):
        response = self.client.get(reverse('login'))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Log in')

    def test_login_with_email(self):
        self.assertRedirects(self.log_in(), reverse('dashboard'))
        self.assertEqual(int(self.client.session['_auth_user_id']), self.user.pk)

    def test_login_email_is_case_insensitive(self):
        self.assertRedirects(self.log_in(' SAM@Example.com '), reverse('dashboard'))

    def test_login_with_username_still_works(self):
        self.assertRedirects(self.log_in('sam'), reverse('dashboard'))

    def test_login_with_email_longer_than_a_username(self):
        # User.username allows 150 characters, User.email allows 254.
        long_email = f'{"a" * 200}@example.com'
        user = User.objects.create_user('longmail', long_email, PASSWORD)
        UserProfile.objects.create(user=user, onboarding_completed=True)
        self.assertRedirects(self.log_in(long_email), reverse('dashboard'))
        self.assertEqual(int(self.client.session['_auth_user_id']), user.pk)

    def test_login_field_allows_an_email_length_value(self):
        # The browser enforces maxlength, so a 150 here would block long emails client-side.
        field = LoginForm().fields['username']
        self.assertEqual(getattr(field, 'max_length', None), 254)
        self.assertEqual(field.widget.attrs['maxlength'], 254)

    def test_login_honours_safe_next(self):
        response = self.log_in(next='/users/')
        self.assertRedirects(response, '/users/', fetch_redirect_response=False)

    def test_login_ignores_external_next(self):
        self.assertRedirects(self.log_in(next='https://evil.example.com/'), reverse('dashboard'))

    # Scenario: Wrong password
    def test_wrong_password_shows_generic_error_and_stays_logged_out(self):
        response = self.log_in(password='definitely-the-wrong-one')
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, 'accounts/login.html')
        self.assertContains(response, 'Invalid email or password')
        self.assertNotIn('_auth_user_id', self.client.session)

    def test_unknown_email_gives_the_same_error_as_wrong_password(self):
        wrong_password = self.log_in(password='definitely-the-wrong-one')
        unknown_email = self.log_in('nobody@example.com')
        self.assertContains(unknown_email, 'Invalid email or password')
        self.assertEqual(
            wrong_password.context['form'].non_field_errors(),
            unknown_email.context['form'].non_field_errors(),
        )

    def test_inactive_account_gets_the_same_generic_error(self):
        self.user.is_active = False
        self.user.save()
        self.assertContains(self.log_in(), 'Invalid email or password')
        self.assertNotIn('_auth_user_id', self.client.session)

    def test_password_is_not_echoed_back_on_failed_login(self):
        response = self.log_in(password='definitely-the-wrong-one')
        self.assertNotContains(response, 'definitely-the-wrong-one')

    def test_session_key_changes_on_login(self):
        self.client.get(reverse('login'))
        key_before = self.client.session.session_key
        self.log_in()
        self.assertNotEqual(self.client.session.session_key, key_before)

    def test_login_post_requires_csrf_token(self):
        strict_client = Client(enforce_csrf_checks=True)
        response = strict_client.post(reverse('login'), {'username': 'sam@example.com', 'password': PASSWORD})
        self.assertEqual(response.status_code, 403)


class LogoutTests(TestCase):
    def test_logout_requires_post_and_clears_session(self):
        self.client.force_login(User.objects.create_user('sam', 'sam@example.com', PASSWORD))
        self.assertEqual(self.client.get(reverse('logout')).status_code, 405)
        response = self.client.post(reverse('logout'))
        self.assertRedirects(response, reverse('home'), fetch_redirect_response=False)
        self.assertNotIn('_auth_user_id', self.client.session)


class LoginThrottleTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user('sam', 'sam@example.com', PASSWORD)
        UserProfile.objects.create(user=self.user, onboarding_completed=True)

    def log_in(self, identifier='sam@example.com', password='wrong-password-123', **extra):
        return self.client.post(reverse('login'), {'username': identifier, 'password': password}, **extra)

    def fail_times(self, count, **kwargs):
        for _ in range(count):
            self.assertEqual(self.log_in(**kwargs).status_code, 200)

    def test_locks_out_after_too_many_failures_even_with_the_right_password(self):
        self.fail_times(5)
        response = self.log_in(password=PASSWORD)
        self.assertEqual(response.status_code, 429)
        self.assertContains(response, 'Too many attempts', status_code=429)
        self.assertIn('Retry-After', response)
        self.assertNotIn('_auth_user_id', self.client.session)

    def test_lockout_is_case_and_whitespace_insensitive(self):
        self.fail_times(5)
        self.assertEqual(self.log_in(' SAM@example.com ', PASSWORD).status_code, 429)

    def test_lockout_expires_after_the_window(self):
        self.fail_times(5)
        ThrottleCounter.objects.update(window_started=timezone.now() - timedelta(minutes=16))
        self.assertEqual(self.log_in(password=PASSWORD).status_code, 302)

    def test_lockout_does_not_apply_to_other_ips(self):
        self.fail_times(5, REMOTE_ADDR='10.0.0.1')
        self.assertEqual(self.log_in(password=PASSWORD, REMOTE_ADDR='10.0.0.2').status_code, 302)

    def test_successful_login_resets_the_counter(self):
        self.fail_times(4)
        self.assertEqual(self.log_in(password=PASSWORD).status_code, 302)
        self.client.post(reverse('logout'))
        self.fail_times(4)

    def test_one_ip_is_blocked_after_spraying_many_identifiers(self):
        for i in range(settings.AUTH_THROTTLE['login_ip'][0]):
            self.log_in(f'user{i}@example.com')
        self.assertEqual(self.log_in('another@example.com').status_code, 429)

    def test_failures_by_others_on_a_shared_ip_do_not_lock_out_a_correct_password(self):
        # Security assessment F-2: 20 failed logins from one IP (a campus NAT) used to block every login from it,
        # including the right password. The IP-wide limit now sits well above that (ADR-016).
        for i in range(20):
            self.assertEqual(self.log_in(f'classmate{i}@example.com').status_code, 200)
        self.assertEqual(self.log_in(password=PASSWORD).status_code, 302)
        self.assertGreater(settings.AUTH_THROTTLE['login_ip'][0], 4 * settings.AUTH_THROTTLE['login'][0])

    def test_throttle_table_stores_hashes_not_identifiers(self):
        self.log_in()
        self.assertTrue(ThrottleCounter.objects.exists())
        for counter in ThrottleCounter.objects.all():
            self.assertEqual(len(counter.key), 64)
            self.assertNotIn('sam', counter.key)

    def test_retry_after_is_the_time_left_in_the_window(self):
        self.fail_times(5)
        ThrottleCounter.objects.update(window_started=timezone.now() - timedelta(minutes=10))
        retry_after = int(self.log_in(password=PASSWORD)['Retry-After'])
        self.assertTrue(5 * 60 - 5 <= retry_after <= 5 * 60 + 1, retry_after)

    def test_blocked_attempts_do_not_extend_the_lockout(self):
        self.fail_times(5)
        started = ThrottleCounter.objects.get(scope='login-id').window_started
        self.log_in()
        self.assertEqual(ThrottleCounter.objects.get(scope='login-id').window_started, started)
        self.assertEqual(ThrottleCounter.objects.get(scope='login-id').count, 5)

    def test_successful_logins_do_not_use_up_the_ip_limit(self):
        for _ in range(25):
            self.assertEqual(self.log_in(password=PASSWORD).status_code, 302)
            self.client.post(reverse('logout'))

    def test_expired_counters_are_pruned(self):
        self.log_in('old@example.com')
        ThrottleCounter.objects.update(window_started=timezone.now() - timedelta(hours=2))
        self.log_in('new@example.com')
        self.assertFalse(
            ThrottleCounter.objects.filter(window_started__lt=timezone.now() - timedelta(hours=1)).exists()
        )

    def test_forged_forwarded_for_entries_cannot_dodge_the_limit(self):
        # Only the second-to-last X-Forwarded-For entry (added by the load balancer) is trusted.
        with override_settings(BEHIND_HTTPS_PROXY=True):
            for i in range(5):
                self.log_in(HTTP_X_FORWARDED_FOR=f'6.6.6.{i}, 9.9.9.9, 130.211.0.1')
            self.assertEqual(
                self.log_in(password=PASSWORD, HTTP_X_FORWARDED_FOR='1.2.3.4, 9.9.9.9, 130.211.0.1').status_code, 429
            )


class RegisterThrottleTests(TestCase):
    def register(self, n, **extra):
        return self.client.post(
            reverse('register'),
            {
                'username': f'user{n}',
                'email': f'user{n}@example.com',
                'password1': 'x',
                'password2': 'x',
            },
            **extra,
        )

    def test_registration_attempts_are_limited_per_ip(self):
        limit = settings.AUTH_THROTTLE['register'][0]
        for n in range(limit):
            self.assertEqual(self.register(n).status_code, 200)
        response = self.register(limit + 1)
        self.assertEqual(response.status_code, 429)
        self.assertIn('Retry-After', response)
        self.assertEqual(self.register(limit + 2, REMOTE_ADDR='10.0.0.9').status_code, 200)

    def test_a_class_can_sign_up_from_one_shared_ip(self):
        # Security assessment F-2: the 11th sign-up from one IP in an hour used to be refused, which blocks a class
        # registering together on campus Wi-Fi (ADR-016).
        for n in range(15):
            response = Client().post(
                reverse('register'),
                {
                    'username': f'student{n}',
                    'email': f'student{n}@example.com',
                    'password1': PASSWORD,
                    'password2': PASSWORD,
                },
            )
            self.assertRedirects(response, reverse('verify_email_sent'), fetch_redirect_response=False)

    def test_viewing_the_form_is_not_counted(self):
        for _ in range(15):
            self.assertEqual(self.client.get(reverse('register')).status_code, 200)

    def sign_up(self, username, email, **extra):
        return self.client.post(
            reverse('register'),
            {'username': username, 'email': email, 'password1': PASSWORD, 'password2': PASSWORD},
            **extra,
        )

    def probes_counted(self):
        row = ThrottleCounter.objects.filter(scope=REGISTER_TAKEN_IP).first()
        return row.count if row else 0

    def use_up_the_probe_budget(self):
        # Only taken usernames reveal an account: the page never says an email is taken (ADR-018).
        User.objects.create_user('taken', 'taken@example.com', PASSWORD)
        for n in range(settings.AUTH_THROTTLE['register_taken'][0]):
            self.assertContains(self.sign_up('taken', f'prober{n}@example.com'), 'already exists')

    def test_answers_that_reveal_an_account_keep_the_old_budget(self):
        # Review of PR #61: the form says when a username is taken, so raising the registration limit to 50 gave
        # probing for accounts 5 times the budget. Those answers have their own limit, as before ADR-016.
        self.assertLess(settings.AUTH_THROTTLE['register_taken'][0], settings.AUTH_THROTTLE['register'][0])
        self.use_up_the_probe_budget()
        response = self.sign_up('taken', 'another-prober@example.com')
        self.assertEqual(response.status_code, 429)
        self.assertIn('Retry-After', response)
        self.assertNotContains(response, 'already exists', status_code=429)
        self.assertContains(self.sign_up('taken', 'prober@example.com', REMOTE_ADDR='10.0.0.9'), 'already exists')

    def test_new_accounts_can_still_sign_up_once_the_probe_budget_is_used_up(self):
        # Review of PR #61: reserving a probe on every POST refused valid new accounts once 10 answers had said
        # "taken". Only answers that would reveal an account are counted now.
        self.use_up_the_probe_budget()
        self.assertRedirects(
            self.sign_up('newcomer', 'newcomer@example.com'),
            reverse('verify_email_sent'),
            fetch_redirect_response=False,
        )

    def test_once_the_probe_budget_is_used_up_a_bad_password_gets_the_same_page_either_way(self):
        # A plain 429 here would be a yes/no answer: a taken username with a bad password would get 429, a free one 200.
        self.use_up_the_probe_budget()

        def errors_for(username):
            response = self.client.post(
                reverse('register'),
                {'username': username, 'email': 'probe@example.com', 'password1': PASSWORD, 'password2': 'different'},
            )
            self.assertEqual(response.status_code, 200)
            self.assertNotContains(response, 'already exists')
            return response.context['form'].errors

        self.assertEqual(errors_for('taken'), errors_for('free'))
        self.assertIn('password2', errors_for('taken'))
        self.assertNotContains(self.client.post(reverse('register'), {'username': 'taken'}), 'already exists')

    def test_a_taken_username_counts_as_a_probe(self):
        User.objects.create_user('taken', 'taken@example.com', PASSWORD)
        for n in range(settings.AUTH_THROTTLE['register_taken'][0]):
            self.assertContains(self.sign_up('Taken', f'other{n}@example.com'), 'already exists')
        self.assertEqual(self.sign_up('Taken', 'last@example.com').status_code, 429)

    def test_answers_that_reveal_nothing_do_not_use_the_probe_budget(self):
        for n in range(settings.AUTH_THROTTLE['register_taken'][0] + 5):
            response = self.register(n)  # passwords too short: an error, but not about an existing account
            self.assertEqual(response.status_code, 200)
            self.assertNotContains(response, 'already exists')
        self.assertEqual(self.probes_counted(), 0)

    @override_settings(AUTH_THROTTLE={**settings.AUTH_THROTTLE, 'email_recipient': (100, 60 * 60)})
    def test_a_taken_email_is_never_a_probe(self):
        # The owner is emailed and the page is the same as for a new address (ADR-018), so nothing is revealed.
        User.objects.create_user('taken', 'taken@example.com', PASSWORD)
        for n in range(settings.AUTH_THROTTLE['register_taken'][0] + 1):
            response = self.sign_up(f'newcomer{n}', 'TAKEN@example.com')
            self.assertRedirects(response, reverse('verify_email_sent'), fetch_redirect_response=False)
        self.assertEqual(self.probes_counted(), 0)

    def test_a_taken_username_caught_by_the_database_counts_as_a_probe(self):
        User.objects.create_user('taken', 'taken@example.com', PASSWORD)
        with mock.patch.object(RegisterForm, 'validate_unique', lambda self: None):
            self.assertContains(self.sign_up('taken', 'racer@example.com'), 'already exists')
        self.assertEqual(self.probes_counted(), 1)


@skipUnless(connection.vendor == 'postgresql', 'row locking needs PostgreSQL; SQLite serializes writes itself')
class ThrottleConcurrencyTests(TransactionTestCase):
    def test_parallel_attempts_share_one_limit(self):
        limit = settings.AUTH_THROTTLE['login'][0]
        barrier = threading.Barrier(20)

        def attempt():
            try:
                barrier.wait()
                return acquire(('login-id', 'k', 'login'))
            finally:
                connection.close()

        with ThreadPoolExecutor(max_workers=20) as pool:
            results = list(pool.map(lambda _: attempt(), range(20)))
        self.assertEqual(results.count(0), limit)
        self.assertEqual(ThrottleCounter.objects.get(scope='login-id', key='k').count, limit)


MEAL_PLAN_SLOTS = {'per_user': 1, 'total': 2, 'lease_seconds': 120, 'retry_after': 15}


@override_settings(MEAL_PLAN_CONCURRENCY=MEAL_PLAN_SLOTS)
class MealPlanSlotTests(TestCase):
    """In-flight limit on "new meal plan" runs (ADR-016). The view-level tests are in nutrition/test_views.py."""

    def running(self, scope):
        row = ThrottleCounter.objects.filter(scope=scope).first()
        return row.count if row else 0

    def test_one_run_per_user_at_a_time(self):
        with meal_plan_slot(1) as first:
            with meal_plan_slot(1) as second:
                self.assertTrue(first)
                self.assertFalse(second)
            self.assertEqual(self.running(MEAL_PLAN_RUNNING_USER), 1)
        self.assertEqual(self.running(MEAL_PLAN_RUNNING_USER), 0)
        with meal_plan_slot(1) as again:
            self.assertTrue(again)

    def test_runs_in_progress_are_capped_for_everyone(self):
        with meal_plan_slot(1) as first, meal_plan_slot(2) as second, meal_plan_slot(3) as third:
            self.assertEqual((first, second, third), (True, True, False))
            # The third user's own slot is given back at once, not held while it waits.
            self.assertEqual(self.running(MEAL_PLAN_RUNNING_ALL), 2)
        self.assertEqual(self.running(MEAL_PLAN_RUNNING_ALL), 0)
        self.assertEqual(ThrottleCounter.objects.filter(scope=MEAL_PLAN_RUNNING_USER, count__gt=0).count(), 0)

    def test_slots_are_given_back_when_the_run_fails(self):
        with self.assertRaises(RuntimeError), meal_plan_slot(1):
            raise RuntimeError('planner crashed')
        self.assertEqual(self.running(MEAL_PLAN_RUNNING_USER), 0)
        self.assertEqual(self.running(MEAL_PLAN_RUNNING_ALL), 0)

    def test_slots_left_by_a_killed_worker_free_up_after_the_lease(self):
        # A worker killed mid-run (Gunicorn timeout, OOM, pod eviction) never reaches its `finally`.
        ThrottleCounter.objects.create(scope=MEAL_PLAN_RUNNING_ALL, key=MEAL_PLAN_RUNNING_ALL, count=2)
        with meal_plan_slot(1) as started:
            self.assertFalse(started)
        ThrottleCounter.objects.filter(scope=MEAL_PLAN_RUNNING_ALL).update(
            window_started=timezone.now() - timedelta(seconds=MEAL_PLAN_SLOTS['lease_seconds'] + 1)
        )
        with meal_plan_slot(1) as started:
            self.assertTrue(started)
            self.assertEqual(self.running(MEAL_PLAN_RUNNING_ALL), 1)

    def test_the_lease_is_longer_than_gunicorns_timeout(self):
        # The lease may only free a slot once its holder must be dead; Gunicorn kills a worker after --timeout.
        cmd = (settings.BASE_DIR / 'Dockerfile').read_text()
        timeout = int(cmd.split('"--timeout", "')[1].split('"')[0])
        self.assertGreater(settings.MEAL_PLAN_CONCURRENCY['lease_seconds'], timeout)


@skipUnless(connection.vendor == 'postgresql', 'parallel connections need PostgreSQL; SQLite serializes writes itself')
@override_settings(MEAL_PLAN_CONCURRENCY=MEAL_PLAN_SLOTS)
class MealPlanSlotConcurrencyTests(TransactionTestCase):
    def test_parallel_requests_for_one_user_get_one_slot(self):
        barrier, finish = threading.Barrier(10), threading.Event()

        def attempt():
            try:
                barrier.wait()
                with meal_plan_slot(1) as started:
                    if started:
                        finish.wait(10)  # hold the slot until every other attempt has answered
                    return started
            finally:
                connection.close()

        with ThreadPoolExecutor(max_workers=10) as pool:
            futures = [pool.submit(attempt) for _ in range(10)]
            # Every attempt but the one holding the slot answers while it is still held.
            deadline = time.monotonic() + 10
            while sum(f.done() for f in futures) < 9 and time.monotonic() < deadline:
                time.sleep(0.01)
            finish.set()
            results = [f.result(10) for f in futures]
        self.assertEqual(results.count(True), 1)
        self.assertEqual(ThrottleCounter.objects.get(scope=MEAL_PLAN_RUNNING_USER).count, 0)


class SetPasswordTests(TestCase):
    """/accounts/password/set/: a first password for accounts made with "Sign up with Spotify" (ADR-010)."""

    def setUp(self):
        self.user = User.objects.create_user('spotify-user', 'spotify@example.com')  # no password: unusable
        UserProfile.objects.create(user=self.user)
        self.client.force_login(self.user)

    def post(self, password=PASSWORD, confirm=None):
        return self.client.post(
            reverse('set_password'),
            {'new_password1': password, 'new_password2': password if confirm is None else confirm},
        )

    def test_page_renders_with_the_login_names(self):
        response = self.client.get(reverse('set_password'))
        self.assertContains(response, 'Set a password')
        self.assertContains(response, 'spotify@example.com')
        self.assertContains(response, 'spotify-user')

    def test_requires_login(self):
        self.client.logout()
        response = self.client.get(reverse('set_password'))
        self.assertRedirects(response, f'{reverse("login")}?next={reverse("set_password")}')

    def test_setting_a_password_keeps_the_user_logged_in_and_continues_to_onboarding(self):
        response = self.post()
        self.assertRedirects(response, reverse('onboarding'), fetch_redirect_response=False)
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password(PASSWORD))
        self.assertEqual(int(self.client.session['_auth_user_id']), self.user.pk)
        self.assertEqual(self.client.get(reverse('onboarding'), follow=True).status_code, 200)

    def test_onboarded_users_continue_to_the_dashboard(self):
        UserProfile.objects.filter(user=self.user).update(onboarding_completed=True)
        self.assertRedirects(self.post(), reverse('dashboard'), fetch_redirect_response=False)

    def test_password_rules_apply(self):
        for password, confirm in (('short', None), ('12345678901', None), (PASSWORD, PASSWORD + 'x')):
            with self.subTest(password=password):
                response = self.post(password, confirm)
                self.assertEqual(response.status_code, 200)
                self.assertContains(response, 'aria-invalid="true"')
        self.user.refresh_from_db()
        self.assertFalse(self.user.has_usable_password())

    def test_an_existing_password_cannot_be_changed_here(self):
        # No old password is asked for, so this page must never replace a real one.
        self.user.set_password(PASSWORD)
        self.user.save()
        self.client.force_login(self.user)
        onboarding = reverse('onboarding')
        self.assertRedirects(self.client.get(reverse('set_password')), onboarding, fetch_redirect_response=False)
        self.assertRedirects(self.post('An0ther-Passw0rd-2026'), onboarding, fetch_redirect_response=False)
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password(PASSWORD))

    def test_post_requires_csrf(self):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.user)
        response = client.post(reverse('set_password'), {'new_password1': PASSWORD, 'new_password2': PASSWORD})
        self.assertEqual(response.status_code, 403)
