"""Workout logging rules (story D-9). Views call these; nothing here reads the request.

Every function that takes a session, entry or set expects one already looked up for the signed-in user (see the
`_owned_*` helpers in views.py), so ownership is checked once, at the edge.
"""

import re
import secrets
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from typing import NamedTuple

from django.db import IntegrityError, transaction
from django.db.models import Case, Max, Q, Value, When
from django.utils import timezone

from .exercise_data import STEADY_CARDIO_IDS
from .models import (
    MAX_CUSTOM_EXERCISES,
    MAX_ENTRIES_PER_SESSION,
    MAX_SETS_PER_ENTRY,
    MAX_TEMPLATE_ITEMS,
    MAX_TEMPLATE_SETS,
    MAX_TEMPLATES,
    Exercise,
    ExerciseSet,
    SessionExercise,
    TemplateExercise,
    WorkoutSession,
    WorkoutTemplate,
)

DEFAULT_TARGET_SETS = 3
DEFAULT_TARGET_REPS = 10
DEFAULT_TARGET_SECONDS = 30
DEFAULT_CARDIO_MINUTES = 20  # steady cardio (a run, a ride) is one long set, not 3 x 30 seconds (PR review)
WEIGHT_STEP_LB = Decimal('5')


def is_steady_cardio(exercise):
    """A run, a ride, a session on a cardio machine: one long set, not short timed sets.

    Catalog exercises are listed by id (the catalog also holds interval moves such as burpees). A user's own exercise
    counts when it is a timed Cardio exercise ("Swimming", "Rowing machine"), the usual case; its target can still be
    changed to short sets (PR review).
    """
    if exercise.owner_id is not None:
        return exercise.category == 'cardio' and exercise.tracking == 'time'
    return exercise.source_id in STEADY_CARDIO_IDS


def default_target(exercise, cardio_minutes=DEFAULT_CARDIO_MINUTES):
    """The (sets, reps or seconds) an exercise starts at when nothing else says: 3 x 10, 3 x 30 s, or one cardio set."""
    if is_steady_cardio(exercise):
        return 1, cardio_minutes * 60
    if exercise.tracking == 'time':
        return DEFAULT_TARGET_SETS, DEFAULT_TARGET_SECONDS
    return DEFAULT_TARGET_SETS, DEFAULT_TARGET_REPS


class WorkoutError(Exception):
    """A request the rules refuse. The message is safe to show the user."""


# --- Sessions ----------------------------------------------------------------------------------


def active_session(user):
    return WorkoutSession.objects.filter(user=user, finished_at__isnull=True).first()


def start_session(user, name, template=None, plan_day=None):
    """Start a workout, or return the one already in progress. Returns (session, created).

    `template` fills it with the template's exercises; `plan_day` (a day from the weekly plan) with that day's.
    Either way, each exercise starts with the sets, weights and reps the user logged for it last time.
    """
    existing = active_session(user)
    if existing:
        return existing, False
    try:
        with transaction.atomic():
            session = WorkoutSession.objects.create(user=user, name=name[:80], template=template)
            if template is not None:
                for item in template.items.select_related('exercise'):
                    add_exercise(session, item.exercise, target_sets=item.target_sets, target_reps=item.target_reps)
            elif plan_day is not None:
                for exercise, sets, target in _plan_exercises(plan_day):
                    add_exercise(session, exercise, target_sets=sets, target_reps=target)
    except IntegrityError:
        # Two "Start" taps raced; the database allowed only one (one_active_workout_per_user).
        return active_session(user), False
    return session, True


def _plan_exercises(plan_day):
    """(catalog exercise, sets, target) for each exercise in a weekly plan day that is in the catalog.

    Plans name each exercise's catalog id (ADR-023); plans saved before that only have the name, which still finds
    the built-in row it was logged against, retired or not.
    """
    items = plan_day.get('exercises', [])
    ids = [item['exercise_id'] for item in items if item.get('exercise_id')]
    by_id = {e.source_id: e for e in Exercise.objects.filter(owner__isnull=True, source_id__in=ids)}
    by_name = {}
    named = Exercise.objects.filter(owner__isnull=True, name__in=[item['name'] for item in items])
    for exercise in named.order_by('is_active'):  # an active row wins over a retired one with the same name
        by_name[exercise.name.lower()] = exercise
    for item in items:
        found = by_id.get(item.get('exercise_id')) or by_name.get(str(item['name']).lower())
        if found is None:
            continue
        low, _high, _unit = parse_target(str(item.get('reps', '')))
        yield found, int(item.get('sets') or DEFAULT_TARGET_SETS), low


def finish_session(session):
    """Save a workout: keep ticked sets, drop the rest, and record when it ended. Returns its summary."""
    if not ExerciseSet.objects.filter(entry__session=session, completed=True).exists():
        raise WorkoutError('Tick at least one set as done before finishing, or cancel the workout.')
    with transaction.atomic():
        ExerciseSet.objects.filter(entry__session=session, completed=False).delete()
        SessionExercise.objects.filter(session=session, sets__isnull=True).delete()
        session.finished_at = timezone.now()
        session.save(update_fields=['finished_at'])
    return session_summary(session)


@dataclass(frozen=True)
class Summary:
    exercises: int
    sets: int
    volume: Decimal
    duration: timedelta


def session_summary(session):
    entries = list(session.entries.prefetch_related('sets'))
    done = [s for entry in entries for s in entry.sets.all() if s.completed]
    return Summary(
        exercises=sum(1 for entry in entries if any(s.completed for s in entry.sets.all())),
        sets=len(done),
        volume=sum((s.volume for s in done), Decimal(0)),
        duration=session.duration,
    )


def set_session_date(session, day: date):
    """Move a logged workout to another day, keeping its time of day and length."""
    length = session.duration if session.finished_at else None
    local = timezone.localtime(session.started_at)
    session.started_at = timezone.make_aware(datetime.combine(day, local.time()), local.tzinfo)
    if length is not None:
        session.finished_at = session.started_at + length


# --- Exercises and sets in a session -----------------------------------------------------------


def last_performance(user, exercise, before=None, exclude_session=None):
    """The completed sets from the last finished workout with this exercise, oldest set first."""
    entries = SessionExercise.objects.filter(
        session__user=user, session__finished_at__isnull=False, exercise=exercise, sets__completed=True
    )
    if before is not None:
        entries = entries.filter(session__started_at__lt=before)
    if exclude_session is not None:
        entries = entries.exclude(session=exclude_session)
    entry = entries.order_by('-session__started_at', '-id').first()
    return list(entry.sets.filter(completed=True)) if entry else []


def _lock(row):
    """Lock `row` (SELECT ... FOR UPDATE) until the surrounding transaction ends.

    The caps below count rows and then insert; without a lock, simultaneous requests could all pass the count and
    together go over it (PR #72 review). Locking the parent (the user, workout, exercise or template) makes them take
    turns. Call it inside transaction.atomic(), together with the insert. SQLite, used only locally, ignores it.
    """
    row._meta.model._default_manager.select_for_update().filter(pk=row.pk).values_list('pk', flat=True).first()


def add_exercise(session, exercise, target_sets=None, target_reps=None):
    """Add an exercise to a workout, prefilled from last time (or empty sets aiming at the target)."""
    with transaction.atomic():
        _lock(session)
        return _add_exercise(session, exercise, target_sets, target_reps)


def _add_exercise(session, exercise, target_sets, target_reps):
    if session.entries.count() >= MAX_ENTRIES_PER_SESSION:
        raise WorkoutError(f'A workout can have up to {MAX_ENTRIES_PER_SESSION} exercises.')
    position = (session.entries.aggregate(top=Max('position'))['top'] or 0) + 1
    entry = SessionExercise.objects.create(session=session, exercise=exercise, position=position)
    _fill_sets(entry, target_sets, target_reps)
    return entry


def _fill_sets(entry, target_sets, target_reps):
    """Give an entry its starting sets: last time's, or empty ones aiming at the target."""
    session, exercise = entry.session, entry.exercise
    previous = last_performance(session.user, exercise, before=session.started_at, exclude_session=session)
    # A finished workout being edited gets sets that are already done; a live one gets sets to tick off.
    done = not session.is_active
    if previous:
        sets = [
            ExerciseSet(entry=entry, position=i, weight=s.weight, reps=s.reps, seconds=s.seconds, completed=done)
            for i, s in enumerate(previous[:MAX_SETS_PER_ENTRY])
        ]
    else:
        default_sets, default_amount = default_target(exercise)
        count = min(target_sets or default_sets, MAX_SETS_PER_ENTRY)
        if exercise.tracking == 'time':
            fields = {'seconds': target_reps or default_amount}
        else:
            fields = {'reps': target_reps or default_amount}
        sets = [ExerciseSet(entry=entry, position=i, completed=False, **fields) for i in range(count)]
    ExerciseSet.objects.bulk_create(sets)


def add_set(entry):
    """Add a set that repeats the entry's last one."""
    with transaction.atomic():
        _lock(entry)
        return _add_set(entry)


def _add_set(entry):
    existing = list(entry.sets.all())
    if len(existing) >= MAX_SETS_PER_ENTRY:
        raise WorkoutError(f'An exercise can have up to {MAX_SETS_PER_ENTRY} sets.')
    last = existing[-1] if existing else None
    position = (last.position + 1) if last else 0
    values = {'weight': last.weight, 'reps': last.reps, 'seconds': last.seconds} if last else {}
    if not values:
        # The exercise's own default: a fresh steady cardio set is 20 minutes, not 30 seconds (PR review).
        amount = default_target(entry.exercise)[1]
        values = {'seconds': amount} if entry.exercise.tracking == 'time' else {'reps': amount}
    complete = not entry.session.is_active and bool(values.get('reps') or values.get('seconds'))
    return ExerciseSet.objects.create(entry=entry, position=position, completed=complete, **values)


def previous_sets(session):
    """{entry id: [sets from last time]}, for the "Previous" column of the logger."""
    return {
        entry.id: last_performance(session.user, entry.exercise, before=session.started_at, exclude_session=session)
        for entry in session.entries.select_related('exercise')
    }


# --- Custom exercises and templates ------------------------------------------------------------


def name_taken(model, user, name, exclude_pk=None, own_only=False):
    """True if the user already has (or, unless own_only, sees a built-in) row with this name, ignoring case.

    Exercises can't reuse a built-in name, or the picker would list two of them; templates only need to differ from
    the user's own, so anyone can have their own "Push Day" beside the example.
    """
    rows = model.objects.filter(owner=user) if own_only else model.objects.visible_to(user)
    rows = rows.filter(name__iexact=name.strip())
    if exclude_pk is not None:
        rows = rows.exclude(pk=exclude_pk)
    return rows.exists()


def check_can_create_exercise(user):
    """Refuse a new custom exercise past the cap. Call inside transaction.atomic() with the insert."""
    _lock(user)
    if Exercise.objects.filter(owner=user).count() >= MAX_CUSTOM_EXERCISES:
        raise WorkoutError(f'You can have up to {MAX_CUSTOM_EXERCISES} exercises of your own.')


def check_can_create_template(user):
    """Refuse a new template past the cap. Call inside transaction.atomic() with the insert."""
    _lock(user)
    if WorkoutTemplate.objects.filter(owner=user).count() >= MAX_TEMPLATES:
        raise WorkoutError(f'You can have up to {MAX_TEMPLATES} templates.')


def exercise_in_history(exercise):
    return SessionExercise.objects.filter(exercise=exercise).exists()


def add_template_item(template, exercise, target_sets=None, target_reps=None):
    default_sets, default_amount = default_target(exercise)
    target_sets = target_sets or default_sets
    if target_reps is None:
        target_reps = default_amount
    with transaction.atomic():
        _lock(template)
        if template.items.count() >= MAX_TEMPLATE_ITEMS:
            raise WorkoutError(f'A template can have up to {MAX_TEMPLATE_ITEMS} exercises.')
        position = (template.items.aggregate(top=Max('position'))['top'] or 0) + 1
        return TemplateExercise.objects.create(
            template=template, exercise=exercise, position=position, target_sets=target_sets, target_reps=target_reps
        )


def unique_template_name(user, name):
    """`name`, or "name (2)", "name (3)", ... so a copy never clashes with a template the user already sees."""
    base = name.strip()[:70] or 'My workout'
    candidate, number = base, 2
    while name_taken(WorkoutTemplate, user, candidate, own_only=True):
        candidate = f'{base} ({number})'
        number += 1
    return candidate


NAME_ATTEMPTS = 5


def _create_template_with_free_name(user, name, **fields):
    """Create a template under the first free "name (n)", retrying if a concurrent request takes it first.

    `unique_template_name()` checks before writing, so two requests can pick the same name; the unique index on
    LOWER(name) per owner refuses the second, and it tries the next free name instead of failing (PR #72 review).
    """
    for _ in range(NAME_ATTEMPTS):
        try:
            with transaction.atomic():
                return WorkoutTemplate.objects.create(owner=user, name=unique_template_name(user, name), **fields)
        except IntegrityError:
            continue
    raise WorkoutError('That name was just taken. Please try again.')


def copy_template(user, source, name=None):
    """A user's own copy of a template (theirs or an example), to edit."""
    with transaction.atomic():
        check_can_create_template(user)
        template = _create_template_with_free_name(user, name or source.name, description=source.description)
        TemplateExercise.objects.bulk_create(
            TemplateExercise(
                template=template,
                exercise=item.exercise,
                position=item.position,
                target_sets=item.target_sets,
                target_reps=item.target_reps,
            )
            for item in source.items.all()
        )
    return template


def template_from_session(user, session, name):
    """Save a logged workout's exercises (with how many sets were done) as a new template."""
    with transaction.atomic():
        check_can_create_template(user)
        template = _create_template_with_free_name(user, name)
        for position, entry in enumerate(session.entries.select_related('exercise').prefetch_related('sets')):
            sets = [s for s in entry.sets.all() if s.completed] or list(entry.sets.all())
            target = max((s.seconds if entry.exercise.tracking == 'time' else s.reps) or 0 for s in sets) if sets else 0
            TemplateExercise.objects.create(
                template=template,
                exercise=entry.exercise,
                position=position,
                # A workout can hold more sets than a template's target allows (PR #72 review).
                target_sets=min(max(1, len(sets)), MAX_TEMPLATE_SETS),
                target_reps=target or DEFAULT_TARGET_REPS,
            )
    return template


# --- Generated templates and swaps (ADR-023) -----------------------------------------------------


def _curated_ids():
    """Catalog ids picked by hand for the weekly plan and the example templates: tried first when generating."""
    from .catalog import TEMPLATES
    from .movements import POOLS

    return {source_id for pool in POOLS.values() for _, source_id in pool} | {
        source_id for _, _, items in TEMPLATES for source_id, _, _ in items
    }


# Friendlier names for a few of the catalog's muscle names, in the generator's checklist.
TARGET_LABELS = {
    'cardiovascular system': 'Cardio (heart and lungs)',
    'delts': 'Delts (shoulders)',
    'lats': 'Lats (upper back sides)',
    'pectorals': 'Pectorals (chest)',
    'spine': 'Lower back',
    'traps': 'Traps (upper back and neck)',
}


def target_choices():
    """[(target muscle, label)] for every muscle the active catalog has strength or cardio work for."""
    targets = (
        Exercise.objects.filter(owner__isnull=True, is_active=True, is_mobility=False)
        .exclude(target='')
        .values_list('target', flat=True)
        .distinct()
        .order_by('target')
    )
    return [(target, TARGET_LABELS.get(target, target.capitalize())) for target in targets]


class Generated(NamedTuple):
    template: WorkoutTemplate
    exercises: int
    missing: list[str]  # chosen muscles with no exercise for the chosen equipment


def generate_template(
    user, name, targets, equipment, count, sets, reps, cardio_minutes=DEFAULT_CARDIO_MINUTES, rng=None
):
    """A new template of `count` catalog exercises for the chosen muscles, using only the chosen equipment.

    Exercises are spread evenly over the muscles, in the order given. For each muscle, the hand-picked exercises
    (plan pools and examples) come first in random order, then the rest of the catalog, so a generated workout is
    usually built from familiar lifts but differs each time. Stretches are left out.
    """
    rng = rng or secrets.SystemRandom()
    curated = _curated_ids()
    candidates = list(
        Exercise.objects.filter(
            owner__isnull=True,
            is_active=True,
            is_mobility=False,
            target__in=targets,
            equipment__in=equipment,
        )
    )
    queues = []
    for target in targets:
        mine = [e for e in candidates if e.target == target]
        first = [e for e in mine if e.source_id in curated]
        rest = [e for e in mine if e.source_id not in curated]
        rng.shuffle(first)
        rng.shuffle(rest)
        queues.append(first + rest)
    chosen: list[Exercise] = []
    seen_names: set[str] = set()
    while len(chosen) < count and any(queues):
        for queue in queues:
            while queue:
                exercise = queue.pop(0)
                if exercise.name.lower() not in seen_names:
                    seen_names.add(exercise.name.lower())
                    chosen.append(exercise)
                    break
            if len(chosen) >= count:
                break
    if not chosen:
        raise WorkoutError('No exercises match those muscles and that equipment. Try adding more equipment.')
    with transaction.atomic():
        check_can_create_template(user)
        template = _create_template_with_free_name(user, name, description='Generated from your choices.')
        TemplateExercise.objects.bulk_create(
            TemplateExercise(
                template=template,
                exercise=exercise,
                position=position,
                **_generated_target(exercise, sets, reps, cardio_minutes),
            )
            for position, exercise in enumerate(chosen)
        )
    covered = {exercise.target for exercise in chosen}
    return Generated(template, len(chosen), [target for target in targets if target not in covered])


def _generated_target(exercise, sets, reps, cardio_minutes):
    """Steady cardio: one set of the chosen minutes. Holds and interval moves: the sets asked for, of 30 seconds."""
    if is_steady_cardio(exercise):
        return {'target_sets': 1, 'target_reps': cardio_minutes * 60}
    if exercise.tracking == 'time':
        return {'target_sets': sets, 'target_reps': DEFAULT_TARGET_SECONDS}
    return {'target_sets': sets, 'target_reps': reps}


MAX_ALTERNATIVES = 24


def alternatives(user, exercise, limit=MAX_ALTERNATIVES):
    """Exercises that work the same muscle, for swapping `exercise` out: same equipment first, then hand-picked ones."""
    rows = Exercise.objects.visible_to(user).exclude(pk=exercise.pk).filter(is_mobility=False)
    rows = rows.filter(target=exercise.target) if exercise.target else rows.filter(category=exercise.category)
    rows = rows.annotate(
        other_equipment=Case(When(equipment=exercise.equipment, then=Value(0)), default=Value(1)),
        not_curated=Case(When(source_id__in=_curated_ids(), then=Value(0)), default=Value(1)),
    )
    return list(rows.order_by('other_equipment', 'not_curated', 'name')[:limit])


def _target_kind(exercise):
    """How an exercise's target is counted: reps, short timed sets (holds, intervals), or one steady cardio set."""
    if is_steady_cardio(exercise):
        return 'cardio'
    return 'time' if exercise.tracking == 'time' else 'reps'


def _swapped_target(old, new, sets, amount):
    """(sets, reps or seconds) after swapping `old` for `new`: kept when both are counted the same way, otherwise the
    new exercise's defaults, so a 20-minute run never becomes a 1,200-second plank, nor a plank a 30-second run."""
    if _target_kind(old) == _target_kind(new):
        return sets, amount
    return default_target(new)


def swap_template_item(item, exercise):
    item.target_sets, item.target_reps = _swapped_target(item.exercise, exercise, item.target_sets, item.target_reps)
    item.exercise = exercise
    item.save(update_fields=['exercise', 'target_sets', 'target_reps'])
    return item


def swap_entry(entry, exercise):
    """Replace an exercise in a workout in progress with another, before any of its sets are done."""
    with transaction.atomic():
        _lock(entry)
        session = entry.session
        if not session.is_active:
            raise WorkoutError('Only a workout in progress can swap exercises. Remove it and add another instead.')
        sets = list(entry.sets.all())
        if any(s.completed for s in sets):
            raise WorkoutError('You have done sets of this exercise already. Add the new exercise instead.')
        first = sets[0] if sets else None
        current = (first.seconds if entry.exercise.tracking == 'time' else first.reps) if first else None
        count, target = _swapped_target(entry.exercise, exercise, len(sets) or None, current)
        entry.sets.all().delete()
        entry.exercise = exercise
        entry.save(update_fields=['exercise'])
        _fill_sets(entry, count, target)
    return entry


# --- Progress against the weekly plan (D-9: "Next plan reflects progress") ----------------------

_RANGE = re.compile(r'(\d+)\s*(?:[-–]\s*(\d+))?\s*(sec|s|min)?', re.IGNORECASE)


def parse_target(text):
    """'8-12' -> (8, 12, 'reps'); '30-45 sec' -> (30, 45, 'sec'); '20 min' -> (1200, 1200, 'sec')."""
    match = _RANGE.search(text or '')
    if not match:
        return DEFAULT_TARGET_REPS, DEFAULT_TARGET_REPS, 'reps'
    low = int(match.group(1))
    high = int(match.group(2) or low)
    unit = (match.group(3) or '').lower()
    if unit == 'min':
        return low * 60, high * 60, 'sec'
    if unit in ('sec', 's'):
        return low, high, 'sec'
    return low, high, 'reps'


def week_bounds(week_start: date):
    start = timezone.make_aware(datetime.combine(week_start, time.min))
    return start, start + timedelta(days=7)


def plan_progress(user, days, week_start: date):
    """{exercise name: suggestion} for this week's plan, from what the user logged last week.

    An exercise earns a suggestion when, in one workout last week, the user completed at least the prescribed
    number of sets and every one of those sets reached the top of the prescribed range. The suggestion is the
    next step up: 5 lb more for weighted lifts, 2 more reps for bodyweight moves, a little longer for timed ones.
    """
    prescribed: dict[str, tuple[int, str]] = {}
    for day in days:
        for item in day.get('exercises', []):
            prescribed.setdefault(item['name'], (int(item.get('sets') or DEFAULT_TARGET_SETS), str(item.get('reps'))))
    if not prescribed:
        return {}
    start, end = week_bounds(week_start - timedelta(days=7))
    name_filter = Q()
    for name in prescribed:
        name_filter |= Q(exercise__name__iexact=name)
    entries = (
        SessionExercise.objects.filter(
            name_filter,
            session__user=user,
            session__finished_at__isnull=False,
            session__started_at__gte=start,
            session__started_at__lt=end,
        )
        .select_related('exercise')
        .prefetch_related('sets')
    )
    suggestions: dict[str, str] = {}
    lookup = {name.lower(): name for name in prescribed}
    for entry in entries:
        planned_name = lookup.get(entry.exercise.name.lower())
        if planned_name is None or planned_name in suggestions:
            continue
        name = planned_name
        sets, target = prescribed[name]
        text = _suggestion(entry, sets, *parse_target(target))
        if text:
            suggestions[name] = text
    return suggestions


def _suggestion(entry, sets_needed, _low, high, unit):
    done = [s for s in entry.sets.all() if s.completed]
    if unit == 'sec':
        values = sorted((s.seconds or 0 for s in done), reverse=True)
    else:
        values = sorted((s.reps or 0 for s in done), reverse=True)
    if len(values) < sets_needed or values[sets_needed - 1] < high:
        return None
    if unit == 'sec':
        step = 120 if high >= 600 else 10
        if high >= 600:
            return f'You finished every set last week. Try {(high + step) // 60} minutes.'
        return f'You held every set last week. Try {high + step} seconds.'
    if entry.exercise.tracking == 'weight_reps':
        # The heaviest weight every prescribed set reached the rep target at: a heavier set that fell short (or a
        # single heavy set) doesn't earn a jump (PR #72 review).
        met = sorted((s.weight or 0 for s in done if (s.reps or 0) >= high), reverse=True)
        top = met[sets_needed - 1]
        if top:
            return f'You hit every rep last week at {_lb(top)} lb. Try {_lb(top + WEIGHT_STEP_LB)} lb.'
    return f'You hit every rep last week. Try {high + 2} reps a set.'


def _lb(value):
    return f'{value.normalize():f}' if value == value.to_integral() else f'{value:.1f}'
