"""Form widgets for the onboarding wizard and the profile settings form.

Choice cards are Django's own RadioSelect / CheckboxSelectMultiple with different templates, so labels, ids,
`checked`, `required` and Django's fieldset/legend wiring are unchanged; each option just gets an icon and a short
description inside its label.
"""

from django import forms


class _ChoiceCardMixin:
    """Adds an icon and a description to each option. Both are written out in the label, never only shown by colour."""

    def __init__(self, *args, details=None, **kwargs):
        # details: {value: (icon, description)}. The icon is decorative (aria-hidden in the template).
        self.details = details or {}
        super().__init__(*args, **kwargs)

    def create_option(self, name, value, label, selected, index, subindex=None, attrs=None):
        option = super().create_option(name, value, label, selected, index, subindex, attrs)  # type: ignore[misc]
        icon, description = self.details.get(str(value), ('', ''))
        option['icon'] = icon
        option['description'] = description
        return option


class ChoiceCardRadioSelect(_ChoiceCardMixin, forms.RadioSelect):
    option_template_name = 'core/widgets/choice_card_option.html'
    template_name = 'core/widgets/choice_cards.html'


class ChoiceCardCheckboxSelect(_ChoiceCardMixin, forms.CheckboxSelectMultiple):
    option_template_name = 'core/widgets/choice_card_option.html'
    template_name = 'core/widgets/choice_cards.html'
