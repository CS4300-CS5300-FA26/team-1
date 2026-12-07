"""The built-in exercise catalog and example templates (story D-9, ADR-023).

The exercises come from data/exercise_catalog.json (built from an MIT-licensed dataset by `build_exercise_catalog`;
the notice in data/LICENSE-exercise-data.txt has to travel with it). `sync_catalog()` runs after every `migrate`
(see `WorkoutsConfig.ready`), the same pattern as the recipe catalog (ADR-008), so CI, tests, local databases and the
production migrate Job all have the current list:

* rows are matched by the file's `id` and updated in place;
* a built-in row from before ADR-023 (no id yet) with exactly the same name as a catalog entry is adopted by that
  entry, so workouts already logged against it keep their history;
* built-in rows that are no longer in the file are marked inactive, not deleted, because logged workouts may still
  point at them.

Every row is validated before anything is written, in one transaction, so a bad file changes nothing.
"""

from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

from django.core.exceptions import ValidationError
from django.db import transaction

from . import exercise_data
from .exercise_data import CATALOG_FILE

# The notice the dataset's copyright holder asks to travel with the data. Shown on every exercise's page.
SOURCE_NOTICE = (
    'Exercise names, muscles and instruction text: MIT License, Copyright (c) 2026 Hasan Emir Yildirim. '
    'See LICENSE-exercise-data.txt. Gym visual images and videos are not included and are not covered by that licence.'
)

CATALOG_FIELDS = [
    'name',
    'category',
    'equipment',
    'tracking',
    'body_part',
    'target',
    'equipment_detail',
    'secondary_muscles',
    'steps',
    'is_mobility',
    'is_active',
]

# The example templates every user can start from or copy: (name, description, [(catalog id, sets, reps or seconds)]).
TEMPLATES = [
    (
        'Push Day',
        'Chest, shoulders, and triceps.',
        [('0025', 4, 8), ('0405', 3, 10), ('0314', 3, 10), ('0334', 3, 12), ('0201', 3, 12)],
    ),
    (
        'Pull Day',
        'Back, rear shoulders, and biceps.',
        [('0150', 4, 10), ('0027', 3, 8), ('0861', 3, 10), ('0378', 3, 15), ('0294', 3, 12)],
    ),
    (
        'Leg Day',
        'Quads, hamstrings, glutes, calves, and core.',
        [('0043', 4, 8), ('0085', 3, 10), ('0739', 3, 12), ('0599', 3, 12), ('0605', 3, 15), ('3665', 3, 45)],
    ),
    (
        'Upper Body',
        'Presses, rows, and arms with dumbbells and a cable machine.',
        [('0289', 3, 10), ('0292', 3, 10), ('0426', 3, 10), ('2616', 3, 12), ('0313', 2, 12), ('0430', 2, 12)],
    ),
    (
        'Lower Body',
        'Squat, hinge, and lunge, plus calves and core.',
        [('1760', 3, 12), ('1459', 3, 10), ('0336', 3, 10), ('0585', 3, 12), ('0417', 3, 15), ('0276', 3, 10)],
    ),
    (
        'Dumbbell Full Body',
        'Everything you need is a pair of dumbbells.',
        [('0413', 3, 10), ('0289', 3, 10), ('0293', 3, 10), ('1459', 3, 10), ('0405', 3, 10), ('0687', 3, 20)],
    ),
    (
        'No-Equipment Full Body',
        'A full workout with just your bodyweight, at home or anywhere.',
        [('3769', 3, 12), ('0662', 3, 10), ('3165', 3, 12), ('3013', 3, 15), ('1460', 3, 10), ('0464', 3, 30)],
    ),
    (
        'Resistance Band Workout',
        'Whole body with one set of bands.',
        [
            ('1004', 3, 15),
            ('1254', 3, 12),
            ('3144', 3, 12),
            ('0997', 3, 12),
            ('1009', 3, 12),
            ('0968', 2, 15),
            ('0998', 2, 15),
        ],
    ),
    (
        'Arm Day',
        'Biceps and triceps, alternating.',
        [('0031', 3, 10), ('0030', 3, 8), ('0313', 3, 12), ('0201', 3, 12), ('0195', 3, 12), ('0333', 3, 12)],
    ),
    (
        'Core Strength',
        'Planks, crunches, and rotation for a stronger midsection.',
        [('0464', 3, 30), ('0276', 3, 12), ('0687', 3, 20), ('0175', 3, 15), ('0620', 3, 12)],
    ),
    (
        'Conditioning Circuit',
        'Short, hard intervals to raise your heart rate.',
        [('0630', 3, 30), ('1160', 3, 30), ('3361', 3, 30), ('0549', 3, 15), ('0685', 1, 600)],
    ),
]


class CatalogError(ValueError):
    """The catalog file is unreadable or has an invalid entry. Nothing was written."""


@dataclass(frozen=True)
class SyncResult:
    exercises: int
    deactivated: int
    templates: int


def slim_catalog(upstream: list[dict[str, Any]]) -> dict[str, Any]:
    """The upstream dataset as FitPro's catalog: English steps, no media, no ten-language copies of the text."""
    exercises = []
    for raw in upstream:
        try:
            exercises.append(
                {
                    'id': raw['id'],
                    # A few upstream names have a mis-encoded degree sign ("45в°").
                    'name': raw['name'].replace('в°', '°').strip(),
                    'body_part': raw['body_part'],
                    'target': raw['target'],
                    'equipment': raw['equipment'],
                    'secondary_muscles': list(raw.get('secondary_muscles') or []),
                    'steps': [step.strip() for step in raw['instruction_steps']['en']],
                }
            )
        except (KeyError, TypeError, AttributeError) as exc:
            raise CatalogError(
                f'Exercise {raw.get("id") if isinstance(raw, dict) else raw!r} is malformed: {exc!r}'
            ) from exc
    return {'notice': SOURCE_NOTICE, 'exercises': exercises}


def read_catalog(path: Path = CATALOG_FILE) -> dict[str, Any]:
    try:
        data = exercise_data.read(path)
    except (OSError, ValueError) as exc:
        raise CatalogError(f'Cannot read {path.name}: {exc}') from exc
    if not (isinstance(data, dict) and isinstance(data.get('exercises'), list)):
        raise CatalogError(f'{path.name} needs an "exercises" list.')
    return data


def _field(raw: Any, name: str, where: str) -> Any:
    try:
        return raw[name]
    except (KeyError, TypeError) as exc:
        raise CatalogError(f'{where} is missing {name!r}.') from exc


def _apply(exercise, raw, where):
    entry = cast(exercise_data.Entry, {name: _field(raw, name, where) for name in exercise_data.Entry.__annotations__})
    if not all(isinstance(entry[name], str) and entry[name].strip() for name in ('id', 'name', 'body_part', 'target')):
        raise CatalogError(f'{where} needs a name, body part and target muscle.')
    steps, muscles = entry['steps'], entry['secondary_muscles']
    if not (isinstance(steps, list) and steps and all(isinstance(s, str) and s.strip() for s in steps)):
        raise CatalogError(f'{where} needs a list of non-empty steps.')
    if not (isinstance(muscles, list) and all(isinstance(m, str) for m in muscles)):
        raise CatalogError(f'{where} needs secondary_muscles as a list of text.')
    exercise.source_id = entry['id']
    exercise.name = exercise_data.display_name(entry['name'])
    exercise.category = exercise_data.category(entry['body_part'])
    exercise.equipment = exercise_data.equipment_class(exercise_data.equipment_of(entry))
    exercise.tracking = exercise_data.tracking(entry)
    exercise.body_part = entry['body_part']
    exercise.target = entry['target']
    exercise.equipment_detail = exercise_data.equipment_of(entry)
    exercise.secondary_muscles = muscles
    exercise.steps = steps
    exercise.is_mobility = exercise_data.is_mobility(entry)
    exercise.is_active = True
    try:
        exercise.full_clean(validate_unique=False, validate_constraints=False)
    except ValidationError as exc:
        raise CatalogError(f'{where} is invalid: {exc.message_dict}') from exc


def load_exercises(data: dict[str, Any]) -> tuple[int, int]:
    """Bring the catalog rows in line with `data`. Returns (exercises in the file, rows marked inactive)."""
    from .models import Exercise

    builtin = list(Exercise.objects.filter(owner__isnull=True))
    by_id = {e.source_id: e for e in builtin if e.source_id}
    # Rows from before ADR-023 have no id; one with exactly a catalog name is taken over by that entry.
    unclaimed = {e.name.lower(): e for e in builtin if not e.source_id}
    seen: set[str] = set()
    to_create: list[Exercise] = []
    to_update: list[Exercise] = []
    for raw in data['exercises']:
        source_id = _field(raw, 'id', 'An exercise')
        where = f'Exercise {source_id!r}'
        if source_id in seen:
            raise CatalogError(f'{where} appears twice.')
        seen.add(source_id)
        exercise = by_id.get(source_id)
        if exercise is None and isinstance(raw.get('name'), str):
            exercise = unclaimed.pop(exercise_data.display_name(raw['name']).lower(), None)
        exercise = exercise or Exercise(owner=None)
        _apply(exercise, raw, where)
        (to_update if exercise.pk else to_create).append(exercise)

    Exercise.objects.bulk_update(to_update, ['source_id', *CATALOG_FIELDS], batch_size=500)
    Exercise.objects.bulk_create(to_create, batch_size=500)
    gone = Exercise.objects.filter(owner__isnull=True, is_active=True).exclude(source_id__in=seen)
    return len(seen), gone.update(is_active=False)


def sync_templates() -> int:
    """Create or update the example templates, and remove examples that are no longer listed."""
    from .models import Exercise, TemplateExercise, WorkoutTemplate

    ids = {source_id for _, _, items in TEMPLATES for source_id, _, _ in items}
    by_id = {e.source_id: e for e in Exercise.objects.filter(owner__isnull=True, is_active=True, source_id__in=ids)}
    missing = ids - set(by_id)
    if missing:
        raise CatalogError(f'Example templates use exercises that are not in the catalog: {sorted(missing)}')
    for name, description, items in TEMPLATES:
        template, _ = WorkoutTemplate.objects.get_or_create(
            owner=None, name=name, defaults={'description': description}
        )
        template.description = description
        template.save()
        template.items.all().delete()
        TemplateExercise.objects.bulk_create(
            TemplateExercise(
                template=template, exercise=by_id[source_id], position=index, target_sets=sets, target_reps=reps
            )
            for index, (source_id, sets, reps) in enumerate(items)
        )
    # Workouts started from a removed example keep their exercises (template is SET_NULL); users' copies are theirs.
    WorkoutTemplate.objects.filter(owner__isnull=True).exclude(name__in=[name for name, _, _ in TEMPLATES]).delete()
    return len(TEMPLATES)


def sync_catalog(path: Path = CATALOG_FILE) -> SyncResult:
    """Load the exercise catalog and the example templates. Safe to run any number of times."""
    data = read_catalog(path)
    with transaction.atomic():
        exercises, deactivated = load_exercises(data)
        templates = sync_templates()
    return SyncResult(exercises=exercises, deactivated=deactivated, templates=templates)
