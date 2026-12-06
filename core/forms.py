from django import forms

from .models import EQUIPMENT_CHOICES, EXPERIENCE_CHOICES, GOAL_CHOICES, MEAL_CHOICES, UserProfile
from .widgets import ChoiceCardCheckboxSelect, ChoiceCardRadioSelect

MIN_HEIGHT_INCHES = 36
MAX_HEIGHT_INCHES = 96

# Icons (decorative) and one-line descriptions for the choice cards.
GOAL_DETAILS = {
    'lose_weight': ('\U0001f525', 'Burn fat with a calorie deficit and more cardio.'),
    'build_muscle': ('\U0001f4aa', 'Get stronger and bigger with progressive lifting.'),
    'maintain': ('⚖️', 'Hold your weight steady and feel fitter.'),
    'endurance': ('\U0001f3c3', 'Go further for longer with more cardio and higher reps.'),
}
EXPERIENCE_DETAILS = {
    'beginner': ('\U0001f331', "New to training, or back after a long break. You'll train 3 days a week."),
    'intermediate': ('\U0001f4c8', "Training regularly for 6+ months. You'll train 4 days a week."),
    'advanced': ('\U0001f3c6', "Years of consistent training. You'll train 5 days a week."),
}
EQUIPMENT_DETAILS = {
    'none': ('\U0001f938', 'Bodyweight moves you can do anywhere.'),
    'dumbbells': ('\U0001f3cb️', 'A pair, an adjustable set, or a rack.'),
    'barbell': ('\U0001f3d7️', 'A bar, plates, and a squat rack or bench.'),
    'machines': ('\U0001f3e2', 'Cable stacks, leg press, lat pulldown.'),
    'bands': ('\U0001f7e2', 'Loop or tube resistance bands.'),
    'cardio': ('\U0001f6b4', 'Treadmill, bike, rower, or elliptical.'),
}
MEAL_DETAILS = {
    'breakfast': ('\U0001f373', ''),
    'lunch': ('\U0001f957', ''),
    'dinner': ('\U0001f372', ''),
}


class HeightFieldsMixin(forms.Form):
    """Height asked as feet and inches, combined into `height_inches` (36-96) in clean()."""

    height_feet = forms.IntegerField(
        label='Feet',
        min_value=3,
        max_value=8,
        error_messages={'required': 'Your height is required.'},
    )
    height_extra_inches = forms.IntegerField(
        label='Inches',
        min_value=0,
        max_value=11,
        required=False,
    )

    def clean(self):
        super().clean()
        cleaned = self.cleaned_data
        feet = cleaned.get('height_feet')
        if feet is not None:
            total = feet * 12 + (cleaned.get('height_extra_inches') or 0)
            if not MIN_HEIGHT_INCHES <= total <= MAX_HEIGHT_INCHES:
                self.add_error('height_feet', 'Enter a height between 3 ft and 8 ft.')
            else:
                cleaned['height_inches'] = total
        return cleaned


class OnboardingForm(forms.ModelForm):
    """Every onboarding answer, all required. The wizard checks the whole set with this before saving the profile."""

    goal = forms.ChoiceField(
        label='Your goal',
        choices=GOAL_CHOICES,
        widget=ChoiceCardRadioSelect(details=GOAL_DETAILS),
        error_messages={'required': 'Your goal is required.'},
    )
    # Height and weight are bounded here, not on the model, so the limits can change
    # without a migration. Generous ranges that still catch typos like 0 or 7000.
    height_inches = forms.IntegerField(
        label='Height (inches)',
        min_value=MIN_HEIGHT_INCHES,
        max_value=MAX_HEIGHT_INCHES,
        error_messages={'required': 'Your height is required.'},
    )
    weight = forms.DecimalField(
        label='Weight (lb)',
        min_value=50,
        max_value=700,
        max_digits=5,
        decimal_places=2,
        widget=forms.NumberInput(attrs={'inputmode': 'decimal', 'step': '0.1'}),
        error_messages={'required': 'Your weight is required.'},
    )
    experience_level = forms.ChoiceField(
        label='Experience level',
        choices=EXPERIENCE_CHOICES,
        widget=ChoiceCardRadioSelect(details=EXPERIENCE_DETAILS),
        error_messages={'required': 'Your experience level is required.'},
    )
    weekly_food_budget = forms.DecimalField(
        label='Weekly food budget ($)',
        min_value=0,
        max_digits=7,
        decimal_places=2,
        widget=forms.NumberInput(attrs={'inputmode': 'decimal', 'step': '0.01'}),
        error_messages={'required': 'Weekly food budget is required.'},
    )
    equipment = forms.MultipleChoiceField(
        label='Available equipment',
        choices=EQUIPMENT_CHOICES,
        widget=ChoiceCardCheckboxSelect(details=EQUIPMENT_DETAILS, attrs={'data-exclusive-choice': 'none'}),
        help_text='"No equipment" can\'t be combined with other equipment.',
        error_messages={'required': 'Select at least one option for available equipment.'},
    )

    planned_meals = forms.MultipleChoiceField(
        label='Which meals should your meal plan cover?',
        choices=MEAL_CHOICES,
        widget=ChoiceCardCheckboxSelect(details=MEAL_DETAILS, attrs={'class': 'choice-cards--compact'}),
        initial=[key for key, _ in MEAL_CHOICES],
        error_messages={'required': 'Choose at least one meal to plan.'},
    )

    class Meta:
        model = UserProfile
        fields = [
            'goal',
            'height_inches',
            'weight',
            'experience_level',
            'weekly_food_budget',
            'planned_meals',
            'equipment',
        ]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # The model fields are blank=True (they're empty until onboarding), which would make
        # the form treat them as optional, so require every question here.
        for name, field in self.fields.items():
            if name != 'height_extra_inches':
                field.required = True
        # Plan all three meals unless the user has already chosen (on the profile, or earlier in the wizard).
        if not self.instance.planned_meals and not self.initial.get('planned_meals'):
            self.initial['planned_meals'] = [key for key, _ in MEAL_CHOICES]

    def clean_equipment(self):
        equipment = self.cleaned_data['equipment']
        if 'none' in equipment and len(equipment) > 1:
            raise forms.ValidationError('"No equipment" can\'t be combined with other equipment.')
        return equipment


class ProfileSettingsForm(HeightFieldsMixin, OnboardingForm):
    """The onboarding answers on one page, for editing them from the profile. Height is asked in feet and inches."""

    field_order = [
        'goal',
        'experience_level',
        'height_feet',
        'height_extra_inches',
        'weight',
        'equipment',
        'weekly_food_budget',
        'planned_meals',
    ]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        del self.fields['height_inches']  # replaced by feet + inches; clean() puts the total back
        if self.instance.height_inches and not self.is_bound:
            self.initial['height_feet'], self.initial['height_extra_inches'] = divmod(self.instance.height_inches, 12)
