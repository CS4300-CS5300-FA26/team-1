"""End-to-end tests for the workout logger (story D-9) in a real browser (Playwright + Chromium), at phone width.

Skipped unless E2E=1 (see e2e/test_meal_plan.py for how to run them). The exercise catalog and example templates are
synced into the test database after migrations (workouts/apps.py). Nothing calls the network.
"""

import os
import re
from decimal import Decimal
from unittest import skipUnless

from django.contrib.auth import get_user_model
from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from django.test import tag
from playwright.sync_api import Browser, Playwright, Route, expect, sync_playwright

from core.models import UserProfile
from workouts.models import ExerciseSet, WorkoutSession

User = get_user_model()
PASSWORD = 'Tr4ining-Plan-2026!'


@tag('e2e')
@skipUnless(os.environ.get('E2E') == '1', 'Set E2E=1 to run browser tests.')
class WorkoutLoggerBrowserTests(StaticLiveServerTestCase):
    playwright: Playwright
    browser: Browser

    @classmethod
    def setUpClass(cls):
        # Playwright's sync API runs an event loop in this thread; the ORM calls between browser steps are synchronous.
        os.environ['DJANGO_ALLOW_ASYNC_UNSAFE'] = 'true'
        super().setUpClass()
        cls.playwright = sync_playwright().start()
        cls.browser = cls.playwright.chromium.launch()

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.playwright.stop()
        super().tearDownClass()
        os.environ.pop('DJANGO_ALLOW_ASYNC_UNSAFE', None)

    def setUp(self):
        self.context = self.browser.new_context(viewport={'width': 390, 'height': 844})
        self.page = self.context.new_page()
        self.addCleanup(self.context.close)
        self.user = User.objects.create_user('lifter', 'lifter@example.com', PASSWORD)
        UserProfile.objects.create(
            user=self.user,
            onboarding_completed=True,
            goal='build_muscle',
            height_inches=70,
            weight=Decimal('180'),
            experience_level='beginner',
            weekly_food_budget=Decimal('60'),
            equipment=['dumbbells', 'barbell', 'machines'],
            planned_meals=['breakfast', 'lunch', 'dinner'],
        )
        self.page.goto(f'{self.live_server_url}/accounts/login/')
        self.page.get_by_label('Email or username').fill('lifter@example.com')
        self.page.get_by_label('Password').fill(PASSWORD)
        self.page.get_by_role('button', name='Log in', exact=True).click()
        self.page.wait_for_url('**/dashboard/')

    def start_push_day(self):
        self.page.goto(f'{self.live_server_url}/workouts/')
        self.page.get_by_role('button', name='Start Push Day').click()
        self.page.wait_for_url('**/workouts/sessions/*/')
        return WorkoutSession.objects.get(user=self.user, finished_at__isnull=True)

    def first_exercise(self):
        return self.page.locator('[data-entry]').first

    def test_finish_waits_for_a_set_that_is_still_saving(self):
        # Regression (PR #72 review): ticking a set saves it in the background; a Finish tapped before that save
        # reached the server finished the workout without the set (or refused to finish).
        session = self.start_push_day()
        held: list[Route] = []
        holding = {'on': True}

        def hold_set_saves(route):
            if holding['on']:
                held.append(route)
            else:
                route.continue_()

        self.page.route('**/workouts/sets/*/', hold_set_saves)

        block = self.first_exercise()
        block.get_by_label('Set 1 weight (lb)').fill('135')
        block.get_by_label('Set 1 done').check()
        self.page.get_by_role('button', name='Finish workout').click()

        self.page.wait_for_timeout(500)
        session.refresh_from_db()
        self.assertTrue(session.is_active, 'Finish was sent before the set was saved')
        self.assertTrue(held, 'the set save never started')

        # Release the save(s); any that queue up behind them now go straight through.
        holding['on'] = False
        for route in held:
            route.continue_()
        expect(self.page.get_by_text('Workout saved: 1 exercise, 1 set.')).to_be_visible()
        session.refresh_from_db()
        self.assertFalse(session.is_active)
        saved = ExerciseSet.objects.get(entry__session=session)
        self.assertEqual((saved.weight, saved.reps, saved.completed), (Decimal('135'), 8, True))

    def tick_first_set_at(self, weight):
        block = self.first_exercise()
        block.get_by_label('Set 1 weight (lb)').fill(weight)
        block.get_by_label('Set 1 done').check()
        expect(self.page.locator('[data-sets-done]')).to_have_text('1')
        return block

    def change_weight_while_offline(self, block, weight):
        self.page.route('**/workouts/sets/*/', lambda route: route.abort())
        block.get_by_label('Set 1 weight (lb)').fill(weight)
        block.get_by_label('Set 1 weight (lb)').blur()
        expect(block.get_by_text('Could not save. Check your connection and try again.')).to_be_visible()

    def test_finish_stops_once_when_a_set_did_not_save(self):
        # Regression (PR #72 review): Finish went ahead after a failed save, so the change was silently lost.
        session = self.start_push_day()
        block = self.tick_first_set_at('135')
        self.change_weight_while_offline(block, '145')

        finish = self.page.get_by_role('button', name='Finish workout')
        finish.click()
        warning = self.page.locator('[data-save-warning]')
        expect(warning).to_have_text(
            '1 set didn’t save (see the messages above). Fix and try again, or tap Finish workout again to finish '
            'without that change.'
        )
        session.refresh_from_db()
        self.assertTrue(session.is_active)

        # Tapping Finish again is the user choosing to finish without the change.
        finish.click()
        expect(self.page.get_by_text('Workout saved: 1 exercise, 1 set.')).to_be_visible()
        saved = ExerciseSet.objects.get(entry__session=session)
        self.assertEqual(saved.weight, Decimal('135'))

    def test_a_retried_save_clears_the_finish_warning(self):
        session = self.start_push_day()
        block = self.tick_first_set_at('135')
        self.change_weight_while_offline(block, '145')

        self.page.unroute('**/workouts/sets/*/')
        block.get_by_label('Set 1 weight (lb)').fill('150')
        block.get_by_label('Set 1 weight (lb)').blur()
        expect(block.get_by_text('Could not save. Check your connection and try again.')).to_be_hidden()

        self.page.get_by_role('button', name='Finish workout').click()
        expect(self.page.get_by_text('Workout saved: 1 exercise, 1 set.')).to_be_visible()
        saved = ExerciseSet.objects.get(entry__session=session)
        self.assertEqual(saved.weight, Decimal('150'))

    def test_a_failed_untick_leaves_the_set_done(self):
        # Regression (PR #72 review): a failed save always unticked the box, so a set the server still had as done
        # looked not done (and Finish then kept it while the warning said it wouldn't).
        session = self.start_push_day()
        block = self.tick_first_set_at('135')
        self.page.route('**/workouts/sets/*/', lambda route: route.abort())
        done = block.get_by_label('Set 1 done')
        done.uncheck()
        expect(block.get_by_text('Could not save. Check your connection and try again.')).to_be_visible()
        expect(done).to_be_checked()
        expect(self.page.locator('[data-sets-done]')).to_have_text('1')
        first = ExerciseSet.objects.filter(entry__session=session).order_by('entry__position', 'position').first()
        assert first is not None
        self.assertTrue(first.completed)

    def test_a_rest_timer_running_across_a_reload_asks_for_a_tap_to_allow_sound(self):
        # Regression (PR #72 review): after a reload the timer carried on, but browsers allow sound only after a tap
        # on the new page, so it ended silently. The first tap or key press now allows it, and a hint asks for one.
        self.start_push_day()
        self.tick_first_set_at('135')
        timer = self.page.get_by_role('region', name='Rest · Barbell Bench Press')
        hint = timer.get_by_text('Tap anywhere to hear the end-of-rest sound.')
        expect(timer).to_be_visible()
        expect(hint).to_be_hidden()

        self.page.reload()
        expect(timer).to_be_visible()
        expect(hint).to_be_visible()
        self.page.locator('h1').click()
        expect(hint).to_be_hidden()
        self.assertTrue(self.page.evaluate('() => !!(window.AudioContext || window.webkitAudioContext)'))

    def test_a_set_error_is_read_with_its_field(self):
        # Regression (PR #72 review): the error line was announced, but not linked to the field it was about.
        self.start_push_day()
        reps = self.first_exercise().get_by_label('Set 1 reps')
        reps.fill('600')
        reps.blur()
        expect(reps).to_have_attribute('aria-invalid', 'true')
        expect(reps).to_have_accessible_description(re.compile(r'Set 1: .*500'))
        expect(reps).to_be_focused()

        reps.fill('10')
        reps.blur()
        expect(reps).not_to_have_attribute('aria-invalid', 'true')
        expect(reps).to_have_accessible_description('')

    def test_ticking_a_set_saves_it_and_starts_the_rest_timer(self):
        session = self.start_push_day()
        block = self.first_exercise()
        block.get_by_label('Set 1 weight (lb)').fill('95')
        block.get_by_label('Set 1 done').check()

        timer = self.page.get_by_role('region', name='Rest · Barbell Bench Press')
        expect(timer).to_be_visible()
        expect(self.page.locator('[data-rest-announce]')).to_have_text('Rest started: 1 minute 30 seconds.')
        expect(self.page.locator('[data-sets-done]')).to_have_text('1')
        first = ExerciseSet.objects.filter(entry__session=session).order_by('entry__position', 'position').first()
        assert first is not None
        self.assertEqual((first.weight, first.completed), (Decimal('95'), True))

        timer.get_by_role('button', name='Skip').click()
        expect(timer).to_be_hidden()
