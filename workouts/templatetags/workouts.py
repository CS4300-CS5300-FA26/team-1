"""Formatting for workout pages: durations, pounds, and set values."""

from datetime import timedelta
from decimal import Decimal

from django import template

register = template.Library()


@register.filter
def duration(value):
    """A timedelta as "1 h 5 min", "42 min", or "under a minute"."""
    if not isinstance(value, timedelta):
        return ''
    minutes = int(value.total_seconds() // 60)
    if minutes < 1:
        return 'under a minute'
    hours, minutes = divmod(minutes, 60)
    if hours:
        return f'{hours} h {minutes} min' if minutes else f'{hours} h'
    return f'{minutes} min'


@register.filter
def pounds(value):
    """1234.5 -> "1,235"; whole pounds with thousands separators."""
    if value in (None, ''):
        return ''
    return f'{Decimal(value):,.0f}'


@register.filter
def weight(value):
    """135.00 -> "135", 137.50 -> "137.5"."""
    if value in (None, ''):
        return ''
    return f'{Decimal(value).normalize():f}'


@register.filter
def set_text(exercise_set):
    """One set in words for summaries: "135 lb × 8", "12 reps", "45 s"."""
    if exercise_set.seconds and not exercise_set.reps:
        return f'{exercise_set.seconds} s'
    if exercise_set.weight:
        return f'{weight(exercise_set.weight)} lb × {exercise_set.reps or 0}'
    return f'{exercise_set.reps or 0} reps'


@register.filter
def get_item(mapping, key):
    """mapping[key] in a template (category labels for <optgroup>s)."""
    return mapping.get(key, key)
