"""Generated templates, swapping, and exercise pages (ADR-023) in a real browser, keyboard only, in both colour schemes.

Skipped unless E2E=1 (see e2e/test_meal_plan.py for how to run them). The exercise catalog and example templates are
synced into the test database after migrations (workouts/apps.py). Nothing calls the network.
"""

import os
from decimal import Decimal
from unittest import skipUnless

from django.contrib.auth import get_user_model
from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from django.test import tag
from playwright.sync_api import Browser, Playwright, expect, sync_playwright

from core.models import UserProfile
from workouts.models import WorkoutTemplate

User = get_user_model()
PASSWORD = 'Tr4ining-Plan-2026!'
MAX_TABS = 80

# What the browser says the focused element is, and whether it shows a focus indicator.
FOCUSED = """() => {
  const el = document.activeElement;
  const style = getComputedStyle(el);
  const label = el.labels && el.labels[0] ? el.labels[0].innerText : '';
  return {
    text: (el.innerText || label || el.getAttribute('aria-label') || el.value || '').trim(),
    tag: el.tagName, type: el.type || '',
    ring: style.outlineStyle !== 'none' && parseFloat(style.outlineWidth) > 0 || style.boxShadow !== 'none',
  };
}"""


@tag('e2e')
@skipUnless(os.environ.get('E2E') == '1', 'Set E2E=1 to run browser tests.')
class ExerciseCatalogKeyboardTests(StaticLiveServerTestCase):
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
        self.user = User.objects.create_user('lifter', 'lifter@example.com', PASSWORD)
        UserProfile.objects.create(
            user=self.user,
            onboarding_completed=True,
            goal='build_muscle',
            height_inches=70,
            weight=Decimal('180'),
            experience_level='beginner',
            weekly_food_budget=Decimal('60'),
            equipment=['dumbbells'],
            planned_meals=['breakfast', 'lunch', 'dinner'],
        )

    def open(self, scheme):
        context = self.browser.new_context(viewport={'width': 1100, 'height': 900}, color_scheme=scheme)
        self.addCleanup(context.close)
        page = context.new_page()
        page.emulate_media(reduced_motion='reduce')
        page.goto(f'{self.live_server_url}/accounts/login/')
        page.get_by_label('Email or username').fill('lifter@example.com')
        page.get_by_label('Password').fill(PASSWORD)
        page.get_by_role('button', name='Log in', exact=True).click()
        page.wait_for_url('**/dashboard/')
        return page

    def tab_to(self, page, text, tag=None):
        """Press Tab until the focused element's text starts with `text`; it must show a focus ring."""
        for _ in range(MAX_TABS):
            page.keyboard.press('Tab')
            focused = page.evaluate(FOCUSED)
            if focused['text'].startswith(text) and (tag is None or focused['tag'] == tag):
                self.assertTrue(focused['ring'], f'No visible focus on {text!r}')
                return focused
        self.fail(f'Tab never reached {text!r}')

    def test_generate_and_swap_with_the_keyboard_in_both_colour_schemes(self):
        for scheme in ('light', 'dark'):
            with self.subTest(scheme=scheme):
                WorkoutTemplate.objects.filter(owner=self.user).delete()
                page = self.open(scheme)
                page.goto(f'{self.live_server_url}/workouts/templates/')
                self.tab_to(page, 'Generate a template')
                page.keyboard.press('Enter')
                page.wait_for_url('**/templates/generate/')

                self.tab_to(page, 'Pectorals')
                page.keyboard.press('Space')
                self.tab_to(page, 'Upper back')
                page.keyboard.press('Space')
                self.tab_to(page, 'Number of exercises', tag='INPUT')
                page.keyboard.press('Control+A')
                page.keyboard.type('4')
                self.tab_to(page, 'Generate template')
                page.keyboard.press('Enter')
                page.wait_for_url('**/workouts/templates/*/')
                expect(page.get_by_role('heading', name='Exercises')).to_be_visible()
                template = WorkoutTemplate.objects.get(owner=self.user)
                self.assertEqual(template.items.count(), 4)

                self.tab_to(page, 'Swap')
                page.keyboard.press('Enter')
                page.wait_for_url('**/items/*/swap/')
                self.tab_to(page, 'Search', tag='BUTTON')
                self.tab_to(page, '', tag='BUTTON')  # the first alternative
                page.keyboard.press('Enter')
                page.wait_for_url('**/workouts/templates/*/#item-*')
                expect(page.get_by_text('Swapped')).to_be_visible()

    def test_exercise_page_is_reached_from_the_library_with_the_keyboard(self):
        page = self.open('dark')
        page.goto(f'{self.live_server_url}/workouts/exercises/?q=goblet')
        self.tab_to(page, 'Dumbbell Goblet Squat')
        page.keyboard.press('Enter')
        expect(page.get_by_role('heading', name='How to do it')).to_be_visible()

    def test_the_templates_heading_row_does_not_touch_the_cards(self):
        page = self.open('light')
        page.goto(f'{self.live_server_url}/workouts/')
        buttons = page.get_by_role('link', name='Generate a template').bounding_box()
        cards = page.locator('section[aria-labelledby="templates-heading"] .grid-auto').bounding_box()
        assert buttons and cards
        self.assertGreaterEqual(cards['y'] - (buttons['y'] + buttons['height']), 12)
