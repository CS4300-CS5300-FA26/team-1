"""The exercise catalog file (data/exercise_catalog.json, ADR-023), read as plain data. No Django imports.

`plans/generator.py` builds weekly plans from it without touching the database, and `catalog.py` loads it into the
Exercise table, so both see exactly the same names. Everything derived from an entry (its display name, the
onboarding equipment it needs, its muscle group and how a set is recorded) is worked out here, once.
"""

import json
import re
from functools import cache
from pathlib import Path
from typing import Any, TypedDict

CATALOG_FILE = Path(__file__).resolve().parent / 'data' / 'exercise_catalog.json'

# Onboarding's equipment keys (core.models.EQUIPMENT_CHOICES) plus 'other', for catalog equipment onboarding doesn't
# ask about (kettlebells, stability balls, ...). Only exercises whose class the user has are suggested to them.
OTHER_EQUIPMENT = 'other'
EQUIPMENT_CLASS = {
    'body weight': 'none',
    'dumbbell': 'dumbbells',
    'barbell': 'barbell',
    'ez barbell': 'barbell',
    'olympic barbell': 'barbell',
    'trap bar': 'barbell',
    'leverage machine': 'machines',
    'smith machine': 'machines',
    'cable': 'machines',
    'sled machine': 'machines',
    'assisted': 'machines',
    'hammer': 'machines',
    'band': 'bands',
    'resistance band': 'bands',
    'stationary bike': 'cardio',
    'elliptical machine': 'cardio',
    'stepmill machine': 'cardio',
    'skierg machine': 'cardio',
    'upper body ergometer': 'cardio',
}

# The catalog's body part -> the app's muscle group (workouts.models.CATEGORY_CHOICES), used for the library filter.
CATEGORY_OF_BODY_PART = {
    'chest': 'chest',
    'back': 'back',
    'neck': 'back',
    'shoulders': 'shoulders',
    'upper arms': 'arms',
    'lower arms': 'arms',
    'upper legs': 'legs',
    'lower legs': 'legs',
    'waist': 'core',
    'cardio': 'cardio',
}

# Entries that are stretches or mobility drills, not strength or cardio work. They stay in the library (with their
# steps) but generated templates, swaps and the weekly plan leave them out.
MOBILITY_PATTERN = re.compile(r'\b(stretch|pose|sequence)\b', re.IGNORECASE)
# Entries the dataset lists as "body weight" whose own steps need equipment (PR review), corrected here so no-equipment
# plans and templates never prescribe them. Found by searching the bodyweight entries' steps for equipment words.
EQUIPMENT_FIXES = {
    '0497': 'smith machine',  # inverted row v. 2: "a bar ... on a Smith machine"
    '0628': 'resistance band',  # monster walk: "a resistance band around your ankles"
    '1766': 'leverage machine',  # self assisted inverse leg curl: "on a leg curl machine"
    '1770': 'dumbbell',  # biceps leg concentration curl: "hold a dumbbell"
    '2400': 'cable',  # inverse leg curl (on pull-up cable machine)
    '3156': 'dumbbell',  # bodyweight standing close-grip one arm row: "hold a dumbbell"
    '3162': 'dumbbell',  # bodyweight standing one arm row: "hold a dumbbell"
    '3193': 'leverage machine',  # glute-ham raise: "the glute-ham raise machine"
}

# Steady-state cardio, done once for minutes (a run, a ride), unlike the catalog's interval moves (burpees, jumps),
# which are done in short timed sets. Picked by hand: the names don't say which is which ("wheel run" is an ab move).
STEADY_CARDIO_IDS = frozenset(
    {
        '0684',  # run (equipment)
        '0685',  # run
        '0798',  # stationary bike walk
        '2138',  # stationary bike run v. 3
        '2141',  # walk elliptical cross trainer
        '2311',  # walking on stepmill
        '2331',  # cycle cross trainer
        '3656',  # short stride run
        '3666',  # walking on incline treadmill
    }
)
_HOLD_PATTERN = re.compile(r'\b(plank|hold|isometric)\b', re.IGNORECASE)
_REPS_ONLY_EQUIPMENT = {'body weight', 'band', 'resistance band', 'stability ball', 'bosu ball', 'roller', 'rope'}
_SMALL_WORDS = {'a', 'an', 'and', 'at', 'for', 'in', 'into', 'of', 'on', 'or', 'the', 'to', 'with', 'v.'}


class Entry(TypedDict):
    id: str
    name: str
    body_part: str
    target: str
    equipment: str
    secondary_muscles: list[str]
    steps: list[str]


def display_name(raw: str) -> str:
    """The catalog's lower-case name, for display: 'push-up (on stability ball)' -> 'Push-Up (on Stability Ball)'."""

    def part(index, text):
        lead = text[: len(text) - len(text.lstrip('('))]
        core = text[len(lead) :]
        if core.lower() == 'ez':
            return lead + 'EZ'
        if index and core.lower() in _SMALL_WORDS:
            return lead + core.lower()
        return lead + core[:1].upper() + core[1:]

    words = []
    for index, word in enumerate(raw.strip().split()):
        # Each part of a hyphenated word on its own: "pike-to-cobra" -> "Pike-to-Cobra".
        words.append('-'.join(part(index + n, piece) for n, piece in enumerate(word.split('-'))))
    return ' '.join(words)


def equipment_of(entry: Entry) -> str:
    """The equipment an entry really needs: the file's value, or its correction in EQUIPMENT_FIXES."""
    return EQUIPMENT_FIXES.get(entry['id'], entry['equipment'])


def equipment_class(equipment: str) -> str:
    return EQUIPMENT_CLASS.get(equipment, OTHER_EQUIPMENT)


def equipment_class_of(entry: Entry) -> str:
    """The onboarding equipment key an entry needs. Cardio on a machine (an incline treadmill, a stationary bike,
    listed as "leverage machine") counts as cardio equipment, which is what someone who has one ticks (PR review)."""
    found = equipment_class(equipment_of(entry))
    if entry['body_part'] == 'cardio' and found == 'machines':
        return 'cardio'
    return found


def category(body_part: str) -> str:
    return CATEGORY_OF_BODY_PART.get(body_part, 'full_body')


def tracking(entry: Entry) -> str:
    """How a set of this exercise is recorded: 'time' (holds, cardio, stretches), 'reps' or 'weight_reps'."""
    if entry['body_part'] == 'cardio' or _HOLD_PATTERN.search(entry['name']) or is_mobility(entry):
        return 'time'
    if equipment_of(entry) in _REPS_ONLY_EQUIPMENT:
        return 'reps'
    return 'weight_reps'


def is_mobility(entry: Entry) -> bool:
    return bool(MOBILITY_PATTERN.search(entry['name']))


def read(path: Path = CATALOG_FILE) -> dict[str, Any]:
    """The raw file: {'notice': ..., 'exercises': [...]}. Raises OSError or ValueError if it can't be read."""
    return json.loads(path.read_text(encoding='utf-8'))


@cache
def entries() -> dict[str, Entry]:
    """{id: entry} for the shipped catalog file, read once per process."""
    return {entry['id']: entry for entry in read()['exercises']}


def name_of(source_id: str) -> str:
    return display_name(entries()[source_id]['name'])
