"""Progress numbers for the dashboard (story D-10), all from the signed-in user's finished workouts.

Everything is computed on request from the logged sets (a user has at most a few hundred workouts a year, and every
query is one indexed range scan on `workout_user_started`), so there are no stored totals to keep in step.
Weeks run Monday to Sunday in the server's time zone, the same weeks as the weekly plan.
"""

from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from decimal import Decimal

from django.db.models import Count, DecimalField, F, Sum
from django.utils import timezone

from plans.generator import TRAINING_DAYS, TRAINING_WEEKDAYS
from plans.models import WeeklyPlan

from .models import ExerciseSet, WorkoutSession

CHART_WEEKS = 8
DAY_LETTERS = ['M', 'T', 'W', 'T', 'F', 'S', 'S']
DAY_NAMES = ['Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday', 'Sunday']


def monday_of(day: date) -> date:
    return day - timedelta(days=day.weekday())


def _start_of(day: date):
    return timezone.make_aware(datetime.combine(day, time.min))


def _finished(user):
    return WorkoutSession.objects.filter(user=user, finished_at__isnull=False)


@dataclass
class WeekPoint:
    week_start: date
    volume: Decimal = Decimal(0)
    workouts: int = 0
    is_current: bool = False

    @property
    def label(self):
        return 'This week' if self.is_current else _short(self.week_start)


def _short(day: date):
    return f'{day.strftime("%b")} {day.day}'


def weekly_volume(user, today: date, weeks: int = CHART_WEEKS) -> list[WeekPoint]:
    """Pounds lifted (weight x reps of done sets) and workouts finished, for each of the last `weeks` weeks."""
    this_monday = monday_of(today)
    first = this_monday - timedelta(weeks=weeks - 1)
    points = {first + timedelta(weeks=i): WeekPoint(first + timedelta(weeks=i)) for i in range(weeks)}
    points[this_monday].is_current = True

    sessions = _finished(user).filter(
        started_at__gte=_start_of(first), started_at__lt=_start_of(this_monday + timedelta(days=7))
    )
    for started_at in sessions.values_list('started_at', flat=True):
        points[monday_of(timezone.localtime(started_at).date())].workouts += 1

    # Summed in Python so each set lands in its week on the local calendar, not the database's.
    sets = ExerciseSet.objects.filter(
        entry__session__in=sessions, completed=True, weight__isnull=False, reps__isnull=False
    ).values_list('entry__session__started_at', 'weight', 'reps')
    for started_at, weight, reps in sets:
        if weight is not None and reps is not None:  # always true here; the filter above excludes empty sets
            points[monday_of(timezone.localtime(started_at).date())].volume += weight * reps
    return list(points.values())


@dataclass
class ThisWeek:
    completed: int
    planned: int
    trained_days: list[bool] = field(default_factory=list)  # Monday first
    planned_days: list[bool] = field(default_factory=list)

    @property
    def percent(self):
        return min(100, round(100 * self.completed / self.planned)) if self.planned else 0

    @property
    def days(self):
        return [
            {
                'letter': DAY_LETTERS[i],
                'name': DAY_NAMES[i],
                'trained': self.trained_days[i],
                'planned': self.planned_days[i],
            }
            for i in range(7)
        ]


def planned_days(user, profile, today: date) -> list[bool]:
    """Which days of this week have a workout: from the saved plan, or the plan's usual weekdays without one.

    Only the saved plan is read; generating one can call the AI trainer, which the dashboard never waits for.
    """
    plan = WeeklyPlan.objects.filter(user=user, week_start=monday_of(today)).first()
    if plan and plan.data.get('days'):
        return [bool(day.get('exercises')) for day in plan.data['days'][:7]]
    count = TRAINING_DAYS.get(profile.experience_level, 3) if profile else 3
    weekdays = TRAINING_WEEKDAYS.get(count, (0, 2, 4))
    return [i in weekdays for i in range(7)]


def this_week(user, profile, today: date) -> ThisWeek:
    monday = monday_of(today)
    started = (
        _finished(user)
        .filter(started_at__gte=_start_of(monday), started_at__lt=_start_of(monday + timedelta(days=7)))
        .values_list('started_at', flat=True)
    )
    trained = [False] * 7
    for started_at in started:
        trained[timezone.localtime(started_at).weekday()] = True
    planned = planned_days(user, profile, today)
    return ThisWeek(completed=len(started), planned=sum(planned), trained_days=trained, planned_days=planned)


def week_streak(user, today: date) -> int:
    """Weeks in a row with at least one workout, ending this week (or last week, if this one has none yet)."""
    weeks = {monday_of(timezone.localtime(s).date()) for s in _finished(user).values_list('started_at', flat=True)}
    week = monday_of(today)
    if week not in weeks:
        week -= timedelta(weeks=1)
    streak = 0
    while week in weeks:
        streak += 1
        week -= timedelta(weeks=1)
    return streak


@dataclass(frozen=True)
class Record:
    exercise: str
    weight: Decimal
    reps: int
    achieved_on: date
    is_new: bool  # set in the last 7 days


def personal_records(user, today: date, limit: int = 5) -> list[Record]:
    """The heaviest set of each weighted exercise, most recent records first."""
    best: dict[str, tuple[Decimal, int, datetime]] = {}
    sets = (
        ExerciseSet.objects.filter(
            entry__session__user=user,
            entry__session__finished_at__isnull=False,
            completed=True,
            weight__gt=0,
            reps__gt=0,
        )
        .order_by('entry__session__started_at', 'id')
        .values_list('entry__exercise__name', 'weight', 'reps', 'entry__session__started_at')
    )
    for name, weight, reps, started_at in sets:
        if weight is None or reps is None:  # excluded by the filter above; keeps the types honest
            continue
        current = best.get(name)
        # Heavier wins; at the same weight, more reps wins. Ties keep the first time it was done.
        if current is None or (weight, reps) > (current[0], current[1]):
            best[name] = (weight, reps, started_at)
    records = [
        Record(
            exercise=name,
            weight=weight,
            reps=reps,
            achieved_on=timezone.localtime(started_at).date(),
            is_new=timezone.localtime(started_at).date() > today - timedelta(days=7),
        )
        for name, (weight, reps, started_at) in best.items()
    ]
    records.sort(key=lambda r: (r.achieved_on, r.weight), reverse=True)
    return records[:limit]


def totals(user):
    finished = _finished(user)
    return {
        'workouts': finished.count(),
        'sets': ExerciseSet.objects.filter(entry__session__in=finished, completed=True).count(),
        'volume': ExerciseSet.objects.filter(entry__session__in=finished, completed=True).aggregate(
            total=Sum(F('weight') * F('reps'), output_field=DecimalField(max_digits=14, decimal_places=2))
        )['total']
        or Decimal(0),
        'exercises': finished.aggregate(n=Count('entries__exercise', distinct=True))['n'],
    }


def change_percent(current: Decimal, previous: Decimal):
    """Week-over-week change in whole percent, or None when last week had nothing to compare with."""
    if not previous:
        return None
    return round((current - previous) / previous * 100)


def volume_chart(points: list[WeekPoint], width: int = 640, height: int = 220):
    """Bar geometry for the weekly volume chart (SVG units), so the template only draws.

    One series, one colour. Bars sit on the baseline with a 4-unit rounded top, a "nice" y-axis maximum with three
    gridlines, and every bar keeps a minimum height of 0 (an empty week shows no bar, and the table says 0).

    The SVG scales with its box, text included, so on narrow screens the template shows the same bars as a list with
    HTML labels instead (`share` is each bar's length there); see `.chart-list` in theme.css (PR #73 review).
    """
    left, right, top, bottom = 56, 8, 12, 28
    plot_w, plot_h = width - left - right, height - top - bottom
    peak = max((p.volume for p in points), default=Decimal(0))
    axis_max = _nice_ceiling(peak)
    slot = plot_w / len(points)
    bar_w = min(44.0, slot * 0.62)
    bars = []
    for index, point in enumerate(points):
        h = float(point.volume) / float(axis_max) * plot_h if axis_max else 0
        x = left + index * slot + (slot - bar_w) / 2
        y = top + plot_h - h
        radius = min(4.0, h, bar_w / 2)
        bars.append(
            {
                'point': point,
                'x': round(x, 1),
                'y': round(y, 1),
                'w': round(bar_w, 1),
                'h': round(h, 1),
                'cx': round(x + bar_w / 2, 1),
                'value_y': round(y - 6, 1),
                'path': _top_rounded_bar(x, y, bar_w, h, radius) if h > 0 else '',
                # Length on the 0-100 track of the narrow-screen list (same scale as the columns).
                'share': round(float(point.volume) / float(axis_max) * 100, 1) if axis_max else 0,
            }
        )
    ticks = (
        [{'value': axis_max * i / 3, 'y': round(top + plot_h - plot_h * i / 3, 1)} for i in range(4)]
        if axis_max
        else [{'value': Decimal(0), 'y': top + plot_h}]
    )
    return {
        'width': width,
        'height': height,
        'left': left,
        'axis_x': left - 8,
        'right': width - right,
        'baseline': top + plot_h,
        'label_y': height - 8,
        'bars': bars,
        'ticks': ticks,
    }


def _nice_ceiling(value: Decimal) -> Decimal:
    if value <= 0:
        return Decimal(0)
    magnitude = Decimal(10) ** (len(str(int(value))) - 1)
    for step in (1, 2, 2.5, 5, 10):
        candidate = magnitude * Decimal(str(step))
        if candidate >= value:
            return candidate
    return magnitude * 10


def _top_rounded_bar(x, y, w, h, r):
    """An SVG path for a bar with rounded top corners and a square foot on the baseline."""
    return (
        f'M{x:.1f},{y + h:.1f} V{y + r:.1f} Q{x:.1f},{y:.1f} {x + r:.1f},{y:.1f} '
        f'H{x + w - r:.1f} Q{x + w:.1f},{y:.1f} {x + w:.1f},{y + r:.1f} V{y + h:.1f} Z'
    )
