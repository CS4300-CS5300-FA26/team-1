"""End-to-end check of the progress dashboard (story D-10) in a real browser (Playwright + Chromium).

Skipped unless E2E=1 (see e2e/test_meal_plan.py for how to run them). Nothing calls the network.
"""

import os
from datetime import timedelta
from decimal import Decimal
from unittest import skipUnless

from django.contrib.auth import get_user_model
from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from django.test import tag
from django.utils import timezone
from playwright.sync_api import Browser, Playwright, sync_playwright

from core.models import UserProfile
from workouts.test_services import catalog, log_workout

User = get_user_model()
PASSWORD = 'Tr4ining-Plan-2026!'

# For the weekly volume chart: which layout shows, and how big its text renders in CSS pixels.
CHART_TEXT = """() => {
  const shown = (el) => getComputedStyle(el).display !== 'none';
  const svg = document.querySelector('.chart__svg');
  const list = document.querySelector('.chart-list');
  const result = {};
  if (shown(svg)) {
    const scale = svg.getBoundingClientRect().width / svg.viewBox.baseVal.width;
    result.svg = scale * parseFloat(getComputedStyle(svg.querySelector('.chart__axis')).fontSize);
  }
  if (shown(list)) {
    result.list = parseFloat(getComputedStyle(list.querySelector('.chart-list__label')).fontSize);
  }
  return result;
}"""


@tag('e2e')
@skipUnless(os.environ.get('E2E') == '1', 'Set E2E=1 to run browser tests.')
class DashboardBrowserTests(StaticLiveServerTestCase):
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
            equipment=['dumbbells', 'barbell', 'machines'],
            planned_meals=['breakfast', 'lunch', 'dinner'],
        )
        bench = catalog('Barbell Bench Press')
        for weeks_ago in range(3):
            started = timezone.now() - timedelta(weeks=weeks_ago, minutes=5)
            log_workout(self.user, bench, [(Decimal('135'), 10, None, True)] * 3, started_at=started)

    def open_dashboard(self, width):
        context = self.browser.new_context(viewport={'width': width, 'height': 900})
        self.addCleanup(context.close)
        page = context.new_page()
        page.goto(f'{self.live_server_url}/accounts/login/')
        page.get_by_label('Email or username').fill('lifter@example.com')
        page.get_by_label('Password').fill(PASSWORD)
        page.get_by_role('button', name='Log in', exact=True).click()
        page.wait_for_url('**/dashboard/')
        return page

    def test_volume_chart_text_stays_readable_at_every_width(self):
        # Regression (PR #73 review): the SVG chart scaled its 12-unit text with it, to about 6px on a phone.
        for width in (320, 390, 768, 1280):
            with self.subTest(width=width):
                page = self.open_dashboard(width)
                sizes = page.evaluate(CHART_TEXT)
                self.assertEqual(len(sizes), 1, f'exactly one chart layout should show: {sizes}')
                self.assertGreaterEqual(next(iter(sizes.values())), 12, sizes)
                if width <= 390:
                    self.assertIn('list', sizes)
                    row = page.locator('.chart-list__row--current')
                    self.assertEqual(row.inner_text().split(), ['This', 'week', '4,050', 'lb'])
