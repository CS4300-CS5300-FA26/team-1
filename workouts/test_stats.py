"""Progress dashboard (story D-10): the numbers in workouts/stats.py and the page that shows them.

The Gherkin scenarios are in features/progress_dashboard.feature.
"""

from datetime import date, datetime, timedelta
from decimal import Decimal

from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from core.models import UserProfile
from plans.models import WeeklyPlan

from . import stats
from .test_services import PASSWORD, catalog, log_workout

MONDAY = date(2026, 11, 30)


def at(day: date, hour=18):
    return timezone.make_aware(datetime(day.year, day.month, day.day, hour))


def make_profile(username='lifter', level='intermediate'):
    user = User.objects.create_user(username, f'{username}@example.com', PASSWORD)
    profile = UserProfile.objects.create(
        user=user,
        onboarding_completed=True,
        goal='build_muscle',
        height_inches=70,
        weight=Decimal('180'),
        experience_level=level,
        weekly_food_budget=Decimal('60'),
        equipment=['dumbbells'],
        planned_meals=['breakfast', 'lunch', 'dinner'],
    )
    return user, profile


def plan_week(user, monday, training_days):
    days = [
        {
            'day': str(i),
            'name': 'Day' if i in training_days else 'Rest',
            'exercises': [{'name': 'Push-Up', 'sets': 3, 'reps': '8-12'}] if i in training_days else [],
        }
        for i in range(7)
    ]
    return WeeklyPlan.objects.create(
        user=user,
        week_start=monday,
        data={
            'days': days,
            'macros': {'calories': 2400, 'protein': 160, 'carbs': 280, 'fat': 67},
            'split': 'upper_lower',
        },
    )


class ThisWeekTests(TestCase):
    def setUp(self):
        self.user, self.profile = make_profile()

    def test_counts_finished_workouts_against_the_saved_plan(self):
        plan_week(self.user, MONDAY, {0, 1, 3, 4})
        for offset in (0, 1, 3):
            log_workout(
                self.user, catalog('Push-Up'), [(None, 10, None, True)], started_at=at(MONDAY + timedelta(days=offset))
            )
        log_workout(
            self.user, catalog('Push-Up'), [(None, 10, None, True)], started_at=at(MONDAY - timedelta(days=1))
        )  # last week
        week = stats.this_week(self.user, self.profile, MONDAY + timedelta(days=4))
        self.assertEqual((week.completed, week.planned, week.percent), (3, 4, 75))
        self.assertEqual(week.trained_days, [True, True, False, True, False, False, False])
        self.assertEqual([d['planned'] for d in week.days], [True, True, False, True, True, False, False])

    def test_without_a_saved_plan_uses_the_experience_level(self):
        for level, planned in (('beginner', 3), ('intermediate', 4), ('advanced', 5)):
            with self.subTest(level=level):
                self.profile.experience_level = level
                self.assertEqual(stats.this_week(self.user, self.profile, MONDAY).planned, planned)

    def test_workouts_in_progress_dont_count(self):
        log_workout(self.user, catalog('Push-Up'), [(None, 10, None, True)], started_at=at(MONDAY), finished=False)
        self.assertEqual(stats.this_week(self.user, self.profile, MONDAY).completed, 0)


class VolumeAndStreakTests(TestCase):
    def setUp(self):
        self.user, self.profile = make_profile()
        self.today = MONDAY + timedelta(days=2)

    def test_weekly_volume_is_weight_times_reps_of_done_sets(self):
        bench = catalog('Barbell Bench Press')
        log_workout(
            self.user,
            bench,
            [(Decimal('100'), 10, None, True), (Decimal('100'), 8, None, True), (Decimal('500'), 10, None, False)],
            started_at=at(MONDAY),
        )
        log_workout(self.user, catalog('Push-Up'), [(None, 20, None, True)], started_at=at(MONDAY + timedelta(days=1)))
        log_workout(self.user, bench, [(Decimal('90'), 10, None, True)], started_at=at(MONDAY - timedelta(days=3)))
        other = User.objects.create_user('other', 'o@example.com', PASSWORD)
        log_workout(other, bench, [(Decimal('300'), 10, None, True)], started_at=at(MONDAY))

        points = stats.weekly_volume(self.user, self.today)

        self.assertEqual(len(points), stats.CHART_WEEKS)
        self.assertEqual(points[-1].week_start, MONDAY)
        self.assertTrue(points[-1].is_current)
        self.assertEqual((points[-1].volume, points[-1].workouts), (Decimal('1800'), 2))
        self.assertEqual((points[-2].volume, points[-2].workouts), (Decimal('900'), 1))
        self.assertEqual(points[0].volume, 0)
        self.assertEqual(points[-1].label, 'This week')
        self.assertEqual(points[-2].label, 'Nov 23')

    def test_streak_counts_weeks_in_a_row(self):
        self.assertEqual(stats.week_streak(self.user, self.today), 0)
        for weeks_ago in (1, 2, 4):
            log_workout(
                self.user,
                catalog('Push-Up'),
                [(None, 10, None, True)],
                started_at=at(MONDAY - timedelta(weeks=weeks_ago)),
            )
        # Nothing yet this week: the streak still counts up to last week.
        self.assertEqual(stats.week_streak(self.user, self.today), 2)
        log_workout(self.user, catalog('Push-Up'), [(None, 10, None, True)], started_at=at(MONDAY))
        self.assertEqual(stats.week_streak(self.user, self.today), 3)

    def test_change_percent(self):
        self.assertIsNone(stats.change_percent(Decimal('100'), Decimal('0')))
        self.assertEqual(stats.change_percent(Decimal('110'), Decimal('100')), 10)
        self.assertEqual(stats.change_percent(Decimal('75'), Decimal('100')), -25)

    def test_personal_records_keep_the_heaviest_set_newest_first(self):
        bench, squat = catalog('Barbell Bench Press'), catalog('Barbell Full Squat')
        log_workout(
            self.user,
            bench,
            [(Decimal('135'), 5, None, True), (Decimal('155'), 3, None, True)],
            started_at=at(MONDAY - timedelta(days=20)),
        )
        log_workout(
            self.user,
            bench,
            [(Decimal('155'), 5, None, True), (Decimal('225'), 1, None, False)],
            started_at=at(MONDAY - timedelta(days=10)),
        )
        log_workout(self.user, squat, [(Decimal('185'), 5, None, True)], started_at=at(MONDAY + timedelta(days=1)))
        log_workout(self.user, catalog('Push-Up'), [(None, 30, None, True)], started_at=at(MONDAY))

        records = stats.personal_records(self.user, self.today)

        self.assertEqual(
            [(r.exercise, r.weight, r.reps) for r in records],
            [('Barbell Full Squat', Decimal('185'), 5), ('Barbell Bench Press', Decimal('155'), 5)],
        )
        self.assertEqual([r.is_new for r in records], [True, False])

    def test_totals(self):
        log_workout(
            self.user, catalog('Barbell Bench Press'), [(Decimal('100'), 10, None, True)], started_at=at(MONDAY)
        )
        log_workout(
            self.user, catalog('Push-Up'), [(None, 10, None, True), (None, 10, None, True)], started_at=at(MONDAY)
        )
        self.assertEqual(stats.totals(self.user), {'workouts': 2, 'sets': 3, 'volume': Decimal('1000'), 'exercises': 2})


class ChartGeometryTests(TestCase):
    def test_bars_sit_on_the_baseline_and_scale_to_a_round_maximum(self):
        points = [
            stats.WeekPoint(MONDAY - timedelta(weeks=1), volume=Decimal('4200')),
            stats.WeekPoint(MONDAY, volume=Decimal('0'), is_current=True),
        ]
        chart = stats.volume_chart(points)
        tall, empty = chart['bars']
        self.assertEqual(chart['ticks'][-1]['value'], Decimal('5000'))
        self.assertAlmostEqual(tall['y'] + tall['h'], chart['baseline'], places=0)
        self.assertTrue(tall['path'].startswith('M'))
        self.assertEqual(empty['path'], '')

    def test_bar_shares_use_the_axis_scale(self):
        points = [
            stats.WeekPoint(MONDAY - timedelta(weeks=1), volume=Decimal('4200')),
            stats.WeekPoint(MONDAY, volume=Decimal('1250'), is_current=True),
        ]
        self.assertEqual([bar['share'] for bar in stats.volume_chart(points)['bars']], [84.0, 25.0])
        self.assertEqual(stats.volume_chart([stats.WeekPoint(MONDAY, is_current=True)])['bars'][0]['share'], 0)

    def test_empty_chart(self):
        chart = stats.volume_chart([stats.WeekPoint(MONDAY, is_current=True)])
        self.assertEqual(len(chart['ticks']), 1)

    def test_nice_ceiling(self):
        self.assertEqual(stats._nice_ceiling(Decimal('0')), 0)
        self.assertEqual(stats._nice_ceiling(Decimal('87')), 100)
        self.assertEqual(stats._nice_ceiling(Decimal('1200')), 2000)
        self.assertEqual(stats._nice_ceiling(Decimal('2300')), 2500)
        self.assertEqual(stats._nice_ceiling(Decimal('9999')), 10000)


class DashboardPageTests(TestCase):
    def setUp(self):
        self.user, self.profile = make_profile()
        self.client.force_login(self.user)
        self.today = timezone.localdate()
        self.monday = self.today - timedelta(days=self.today.weekday())

    def test_no_history_prompts_a_first_workout(self):
        response = self.client.get(reverse('dashboard'))
        self.assertContains(response, 'Complete your first workout')
        self.assertContains(response, f'href="{reverse("workouts")}"')
        self.assertContains(response, '0 of 4 workouts completed')

    def test_with_history_shows_the_week_the_chart_and_records(self):
        plan_week(self.user, self.monday, {0, 1, 3, 4})
        for _ in range(3):
            log_workout(
                self.user,
                catalog('Barbell Bench Press'),
                [(Decimal('100'), 10, None, True)],
                started_at=timezone.now() - timedelta(minutes=5),
            )
        log_workout(
            self.user,
            catalog('Barbell Bench Press'),
            [(Decimal('80'), 10, None, True)],
            # Exactly a week back is always last week; 8 days back was two weeks back on a Monday.
            started_at=timezone.now() - timedelta(days=7),
        )

        response = self.client.get(reverse('dashboard'))

        self.assertContains(response, '3 of 4 workouts completed')
        self.assertNotContains(response, 'Complete your first workout')
        self.assertContains(response, 'Weekly volume')
        self.assertContains(response, 'class="chart__bar"')
        self.assertContains(response, 'This week: 3,000 pounds, 3 workouts')
        # The narrow-screen list of the same bars (PR #73 review): this week's 3,000 lb on a 5,000 lb axis.
        self.assertContains(response, '<span class="chart-list__label">This week</span>', html=False)
        self.assertContains(response, '<rect class="chart-list__bar" width="60.0" height="10"></rect>', html=True)
        self.assertContains(response, '<span class="chart-list__value">3,000 lb</span>', html=True)
        self.assertContains(response, 'Show as a table')
        self.assertContains(response, 'Personal bests')
        self.assertContains(response, '100 lb × 10')
        self.assertContains(response, 'Up 275%')

    def test_links_to_every_main_feature(self):
        response = self.client.get(reverse('dashboard'))
        for name in ('workouts', 'this_week', 'meal_plan', 'grocery_list', 'nutrition', 'user_profile', 'edit_profile'):
            with self.subTest(link=name):
                self.assertContains(response, f'href="{reverse(name)}"')

    def test_offers_todays_planned_workout_or_resume(self):
        plan_week(self.user, self.monday, set(range(7)))
        response = self.client.get(reverse('dashboard'))
        self.assertContains(response, f'action="{reverse("workout_start_today")}"')
        self.client.post(reverse('workout_start'))
        self.assertContains(self.client.get(reverse('dashboard')), 'Resume Workout')

    def test_only_the_signed_in_users_numbers(self):
        other, _ = make_profile('other')
        log_workout(other, catalog('Barbell Deadlift'), [(Decimal('405'), 1, None, True)], started_at=timezone.now())
        response = self.client.get(reverse('dashboard'))
        self.assertNotContains(response, 'Barbell Deadlift')
        self.assertContains(response, 'Complete your first workout')

    def test_never_generates_a_plan(self):
        # Generating can call the AI trainer; the dashboard reads only what is saved.
        self.client.get(reverse('dashboard'))
        self.assertFalse(WeeklyPlan.objects.filter(user=self.user).exists())
