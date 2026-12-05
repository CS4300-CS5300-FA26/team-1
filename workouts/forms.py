from django import forms

from .models import REST_CHOICES, Exercise, ExerciseSet, TemplateExercise, WorkoutSession, WorkoutTemplate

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
    class Meta:
        model = Exercise
        fields = ['name', 'category', 'equipment', 'tracking']
        labels = {'name': 'Exercise name', 'tracking': 'What do you record for each set?'}
        help_texts = {'tracking': 'Time is for holds and cardio, like a plank or a run.'}

    def __init__(self, *args, user, **kwargs):
        super().__init__(*args, **kwargs)
        self.user = user
        self.fields['equipment'].label = 'Equipment'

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
    target_sets = forms.IntegerField(label='Sets', min_value=1, max_value=10)
    target_reps = forms.IntegerField(label='Reps', min_value=1, max_value=MAX_SECONDS)

    class Meta:
        model = TemplateExercise
        fields = ['target_sets', 'target_reps']


class SaveAsTemplateForm(forms.Form):
    name = forms.CharField(label='Template name', max_length=70)
