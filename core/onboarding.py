"""The onboarding wizard (story D-2): one question per screen, answers kept in the session until the user finishes.

Each step is a small form that validates only its own questions. Answers are stored in the session as plain strings
(and lists of strings), never on the profile, so leaving half-way changes nothing. The review screen re-validates
every answer with the full `OnboardingForm` and only then saves the profile in one write (see ADR-020).

The same wizard runs again when a user who already finished chooses "Redo onboarding" on their profile: their
saved settings stay in place, and keep driving their plans, until they finish the new run.
"""

from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from django import forms
from django.utils.datastructures import MultiValueDict

from .forms import HeightFieldsMixin, OnboardingForm

SESSION_KEY = 'onboarding_draft'


class StepForm(OnboardingForm):
    """`OnboardingForm` cut down to one step's questions, so each step uses exactly the same fields and messages."""

    step_fields: tuple[str, ...] = ()

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for name in list(self.fields):
            if name not in self.step_fields:
                del self.fields[name]


class GoalStepForm(StepForm):
    step_fields = ('goal',)


class ExperienceStepForm(StepForm):
    step_fields = ('experience_level',)


class EquipmentStepForm(StepForm):
    step_fields = ('equipment',)


class FoodStepForm(StepForm):
    step_fields = ('weekly_food_budget', 'planned_meals')


class BodyStepForm(HeightFieldsMixin, forms.Form):
    """Height in feet and inches (stored as total inches) and weight in pounds."""

    weight = OnboardingForm.base_fields['weight']

    field_order = ['height_feet', 'height_extra_inches', 'weight']


@dataclass(frozen=True)
class Step:
    slug: str
    title: str  # the question, used as the page heading
    nav_label: str  # short name in the step list and on the review screen
    lede: str
    form_class: type[forms.BaseForm]
    fields: tuple[str, ...]  # the answers (OnboardingForm field names) this step fills in


STEPS = [
    Step(
        'goal',
        "What's your main goal?",
        'Goal',
        'We use it to set your calories and shape your workouts. You can change it any time.',
        GoalStepForm,
        ('goal',),
    ),
    Step(
        'body',
        'Tell us a little about you',
        'About you',
        'Your height and weight set your daily calorie and protein targets. Only you can see them.',
        BodyStepForm,
        ('height_inches', 'weight'),
    ),
    Step(
        'experience',
        'How much have you trained before?',
        'Experience',
        'This sets how many days a week you train and how your week is split.',
        ExperienceStepForm,
        ('experience_level',),
    ),
    Step(
        'equipment',
        'What equipment can you use?',
        'Equipment',
        'Pick everything you have access to. Every workout has a bodyweight option, so nothing is required.',
        EquipmentStepForm,
        ('equipment',),
    ),
    Step(
        'food',
        'Plan your meals and budget',
        'Food',
        'We build a week of meals and a grocery list that fit what you want to spend.',
        FoodStepForm,
        ('weekly_food_budget', 'planned_meals'),
    ),
]

STEPS_BY_SLUG = {step.slug: step for step in STEPS}
LIST_FIELDS = {'equipment', 'planned_meals'}


# --- The draft in the session ------------------------------------------------------------------


def get_draft(session) -> dict[str, Any] | None:
    draft = session.get(SESSION_KEY)
    if not isinstance(draft, dict) or not isinstance(draft.get('answers'), dict):
        return None
    return draft


def start_draft(session, redo=False) -> dict[str, Any]:
    draft = {'answers': {}, 'redo': redo}
    session[SESSION_KEY] = draft
    return draft


def clear_draft(session):
    session.pop(SESSION_KEY, None)


def _to_session_value(value):
    if isinstance(value, list):
        return [str(item) for item in value]
    if isinstance(value, Decimal):
        return format(value.normalize(), 'f') if value == value.to_integral() else str(value)
    return str(value)


def save_step_answers(session, draft, step: Step, cleaned_data):
    for name in step.fields:
        draft['answers'][name] = _to_session_value(cleaned_data[name])
    session[SESSION_KEY] = draft  # reassign so the session is marked as changed


def step_is_answered(draft, step: Step) -> bool:
    answers = draft['answers']
    return all(answers.get(name) not in (None, '', []) for name in step.fields)


def first_unanswered_step(draft) -> Step | None:
    return next((step for step in STEPS if not step_is_answered(draft, step)), None)


def step_initial(draft, step: Step) -> dict[str, Any]:
    """What the step's form shows when the user comes back to it.

    Draft values are only ever shown as initial values, which the step's form validates again on submit. The one
    conversion (total inches to feet and inches) treats a malformed height as unanswered instead of erroring, so a
    tampered or outdated session just asks the question again (PR #71 review).
    """
    answers = {name: draft['answers'][name] for name in step.fields if name in draft['answers']}
    if step.slug == 'body' and 'height_inches' in answers:
        total = answers.pop('height_inches')
        if isinstance(total, str) and total.isdigit():
            answers['height_feet'], answers['height_extra_inches'] = divmod(int(total), 12)
    return answers


def full_form(draft, instance) -> OnboardingForm:
    """Every answer bound to the full questionnaire, for the final check before saving."""
    data: MultiValueDict[str, str] = MultiValueDict()
    for name, value in draft['answers'].items():
        if name in LIST_FIELDS and isinstance(value, list):
            data.setlist(name, value)
        elif name not in LIST_FIELDS and isinstance(value, str):
            data[name] = value
    return OnboardingForm(data, instance=instance)


def step_for_field(name) -> Step:
    return next((step for step in STEPS if name in step.fields), STEPS[0])


def review_rows(cleaned: dict[str, Any]) -> list[dict[str, Any]]:
    """One row per step for the review screen, in words.

    Takes `OnboardingForm.cleaned_data`, never the raw session draft, so a malformed answer can't break the page.
    """
    form = OnboardingForm()

    def label(field, key):
        return dict(form.fields[field].choices).get(key, key)  # type: ignore[attr-defined]

    feet, inches = divmod(cleaned['height_inches'], 12)
    values = {
        'goal': [label('goal', cleaned['goal'])],
        'body': [f'{feet} ft {inches} in', f'{cleaned["weight"]} lb'],
        'experience': [label('experience_level', cleaned['experience_level'])],
        'equipment': [label('equipment', key) for key in cleaned['equipment']],
        'food': [
            f'${cleaned["weekly_food_budget"]:.2f} a week',
            ', '.join(str(label('planned_meals', key)) for key in cleaned['planned_meals']),
        ],
    }
    return [{'step': step, 'values': values[step.slug]} for step in STEPS]
