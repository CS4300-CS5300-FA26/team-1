from typing import cast

from django import forms
from django.core.validators import MaxValueValidator

from core.widgets import ChoiceCardCheckboxSelect

from .models import (
    EXERCISE_EQUIPMENT_CHOICES,
    MAX_GENERATED_EXERCISES,
    MAX_TEMPLATE_SETS,
    MIN_GENERATED_EXERCISES,
    REST_CHOICES,
    Exercise,
    ExerciseSet,
    TemplateExercise,
    WorkoutSession,
    WorkoutTemplate,
)

MAX_WEIGHT_LB = 1500
MAX_REPS = 500
MAX_SECONDS = 4 * 60 * 60


def rest_label(seconds):
    if seconds == 0:
        return 'Off'
    minutes, rest = divmod(seconds, 60)
    if not minutes:
        return f'{rest} sec'
    return f'{minutes}:{rest:02d}'


class SetForm(forms.ModelForm):
    """One set: weight (lb), reps or seconds, and whether it's done. A done set needs reps (or seconds)."""

    weight = forms.DecimalField(
        label='Weight (lb)',
        required=False,
        min_value=0,
        max_value=MAX_WEIGHT_LB,
        max_digits=6,
        decimal_places=2,
        widget=forms.NumberInput(attrs={'inputmode': 'decimal', 'step': '0.5'}),
    )
    reps = forms.IntegerField(
        label='Reps',
        required=False,
        min_value=0,
        max_value=MAX_REPS,
        widget=forms.NumberInput(attrs={'inputmode': 'numeric'}),
    )
    seconds = forms.IntegerField(
        label='Seconds',
        required=False,
        min_value=0,
        max_value=MAX_SECONDS,
        widget=forms.NumberInput(attrs={'inputmode': 'numeric'}),
    )

    class Meta:
        model = ExerciseSet
        fields = ['weight', 'reps', 'seconds', 'completed']

    def __init__(self, *args, tracking='weight_reps', html_form=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.tracking = tracking
        if tracking == 'time':
            del self.fields['weight']
            del self.fields['reps']
        else:
            del self.fields['seconds']
            if tracking == 'reps':
                del self.fields['weight']
        # Show 135, not 135.00.
        if self.instance.weight is not None and not self.is_bound:
            self.initial['weight'] = format(self.instance.weight.normalize(), 'f')
        # The logger lays sets out as table rows, and a <form> can't wrap a <tr>, so each input names its form.
        if html_form:
            for field in self.fields.values():
                field.widget.attrs['form'] = html_form

    def clean(self):
        cleaned = super().clean() or self.cleaned_data
        if cleaned.get('completed'):
            if self.tracking == 'time' and not cleaned.get('seconds'):
                self.add_error('seconds', 'Enter how many seconds before marking the set done.')
            elif self.tracking != 'time' and not cleaned.get('reps'):
                self.add_error('reps', 'Enter your reps before marking the set done.')
        return cleaned


class RestForm(forms.Form):
    rest_seconds = forms.TypedChoiceField(
        label='Rest timer',
        coerce=int,
        choices=[(seconds, rest_label(seconds)) for seconds in REST_CHOICES],
    )


class SessionDetailsForm(forms.ModelForm):
    date = forms.DateField(label='Date', widget=forms.DateInput(attrs={'type': 'date'}))

    class Meta:
        model = WorkoutSession
        fields = ['name', 'notes']
        labels = {'name': 'Workout name', 'notes': 'Notes'}
        widgets = {'notes': forms.Textarea(attrs={'rows': 3})}

    def __init__(self, *args, show_date=True, **kwargs):
        super().__init__(*args, **kwargs)
        if not show_date:
            del self.fields['date']


class ExerciseForm(forms.ModelForm):
    name = forms.CharField(label='Exercise name', max_length=80)

    class Meta:
        model = Exercise
        fields = ['name', 'category', 'equipment', 'tracking']
        labels = {'name': 'Exercise name', 'tracking': 'What do you record for each set?'}
        help_texts = {'tracking': 'Time is for holds and cardio, like a plank or a run.'}

    def __init__(self, *args, user, **kwargs):
        super().__init__(*args, **kwargs)
        self.user = user
        self.fields['equipment'].label = 'Equipment'
        # Logged sets are shown (and edited) by the exercise's tracking mode, so changing it once the exercise is in a
        # workout would hide the values already recorded (PR #72 review). A disabled field ignores what is posted.
        if self.instance.pk:
            from .services import exercise_in_history

            if exercise_in_history(self.instance):
                tracking = self.fields['tracking']
                tracking.disabled = True
                tracking.help_text = (
                    'This exercise is in your workout history, so what you record for each set can’t change. '
                    'Create a new exercise to track it a different way.'
                )

    def clean_name(self):
        from .services import name_taken

        name = ' '.join(self.cleaned_data['name'].split())
        if not name:
            raise forms.ValidationError('Enter a name.')
        if name_taken(Exercise, self.user, name, exclude_pk=self.instance.pk):
            raise forms.ValidationError('You already have an exercise with this name.')
        return name


class TemplateForm(forms.ModelForm):
    class Meta:
        model = WorkoutTemplate
        fields = ['name', 'description']
        labels = {'name': 'Template name', 'description': 'Description (optional)'}

    def __init__(self, *args, user, **kwargs):
        super().__init__(*args, **kwargs)
        self.user = user

    def clean_name(self):
        from .services import name_taken

        name = ' '.join(self.cleaned_data['name'].split())
        if not name:
            raise forms.ValidationError('Enter a name.')
        if name_taken(WorkoutTemplate, self.user, name, exclude_pk=self.instance.pk, own_only=True):
            raise forms.ValidationError('You already have a template with this name.')
        return name


class TemplateItemForm(forms.ModelForm):
    target_sets = forms.IntegerField(label='Sets', min_value=1, max_value=MAX_TEMPLATE_SETS)
    target_reps = forms.IntegerField(label='Reps', min_value=1, max_value=MAX_SECONDS)

    class Meta:
        model = TemplateExercise
        fields = ['target_sets', 'target_reps']

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # The target fills new sets, so it gets the same limit the logger puts on a set: reps for most exercises,
        # seconds for timed ones (PR #72 review).
        timed = self.instance.exercise_id and self.instance.exercise.tracking == 'time'
        limit = MAX_SECONDS if timed else MAX_REPS
        target = cast(forms.IntegerField, self.fields['target_reps'])
        target.label = 'Seconds' if timed else 'Reps'
        target.max_value = limit
        target.validators = [v for v in target.validators if not isinstance(v, MaxValueValidator)]
        target.validators.append(MaxValueValidator(limit))
        target.widget.attrs['max'] = limit


class SaveAsTemplateForm(forms.Form):
    name = forms.CharField(label='Template name', max_length=70)


class GenerateTemplateForm(forms.Form):
    """What to build a template from (ADR-023): muscles, the equipment to use, and how big a workout."""

    name = forms.CharField(label='Template name', max_length=70, initial='My generated workout')
    targets = forms.MultipleChoiceField(
        label='Muscles to train',
        help_text='Exercises are shared evenly between the muscles you pick.',
        widget=ChoiceCardCheckboxSelect(attrs={'class': 'choice-cards--compact'}),
    )
    equipment = forms.MultipleChoiceField(
        label='Equipment you can use',
        choices=EXERCISE_EQUIPMENT_CHOICES,
        widget=ChoiceCardCheckboxSelect(attrs={'class': 'choice-cards--compact'}),
    )
    count = forms.IntegerField(
        label='Number of exercises',
        min_value=MIN_GENERATED_EXERCISES,
        max_value=MAX_GENERATED_EXERCISES,
        initial=6,
    )
    sets = forms.IntegerField(label='Sets per exercise', min_value=1, max_value=MAX_TEMPLATE_SETS, initial=3)
    reps = forms.IntegerField(
        label='Reps per set',
        min_value=1,
        max_value=100,
        initial=10,
        help_text='Timed exercises, like planks, start at 30 seconds instead.',
    )
    cardio_minutes = forms.IntegerField(
        label='Minutes for steady cardio',
        min_value=5,
        max_value=120,
        initial=20,
        help_text='Runs, rides and other steady cardio are one set of this many minutes.',
    )

    def __init__(self, *args, target_choices, **kwargs):
        super().__init__(*args, **kwargs)
        cast(forms.MultipleChoiceField, self.fields['targets']).choices = target_choices

    def clean(self):
        cleaned = super().clean() or self.cleaned_data
        targets, count = cleaned.get('targets') or [], cleaned.get('count')
        # Each muscle gets at least one exercise, so more muscles than exercises would leave some out (PR review).
        if count and len(targets) > count:
            self.add_error(
                'targets',
                f'You picked {len(targets)} muscles but only {count} exercises. '
                'Pick fewer muscles or ask for more exercises.',
            )
        return cleaned
