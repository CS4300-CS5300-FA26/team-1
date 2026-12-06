"""Workout logging (story D-9): exercises, templates, and the sessions, exercises and sets a user logs.

Built-in rows (the exercise catalog and the example templates) have no owner and are kept in step with
workouts/catalog.py after every migrate. Everything a user creates or logs has an owner and is only ever shown to,
or changed by, that user (see ADR-021).
"""

from django.contrib.auth.models import User
from django.db import models
from django.db.models import F, Q
from django.db.models.functions import Lower
from django.utils import timezone

from core.models import EQUIPMENT_CHOICES

CATEGORY_CHOICES = [
    ('chest', 'Chest'),
    ('back', 'Back'),
    ('legs', 'Legs'),
    ('shoulders', 'Shoulders'),
    ('arms', 'Arms'),
    ('core', 'Core'),
    ('cardio', 'Cardio'),
    ('full_body', 'Full body'),
]

# What a set records for the exercise. Weight is optional for "weight_reps" (an empty bar, assisted machines).
TRACKING_CHOICES = [
    ('weight_reps', 'Weight and reps'),
    ('reps', 'Reps only'),
    ('time', 'Time'),
]

REST_CHOICES = [0, 30, 45, 60, 90, 120, 150, 180, 240, 300]
DEFAULT_REST_SECONDS = 90

# Caps that keep one account from filling the database (validated in services.py before writing).
MAX_CUSTOM_EXERCISES = 200
MAX_TEMPLATES = 50
MAX_TEMPLATE_ITEMS = 30
MAX_ENTRIES_PER_SESSION = 30
MAX_SETS_PER_ENTRY = 20
MAX_TEMPLATE_SETS = 10  # a template's target sets (the editor's limit too)


class VisibleToQuerySet(models.QuerySet):
    def visible_to(self, user):
        """Built-in rows plus the user's own; never another user's."""
        return self.filter(Q(owner__isnull=True) | Q(owner=user))


class Exercise(models.Model):
    owner = models.ForeignKey(
        User, null=True, blank=True, on_delete=models.CASCADE, related_name='custom_exercises'
    )  # null: part of the built-in catalog
    name = models.CharField(max_length=80)
    category = models.CharField(max_length=20, choices=CATEGORY_CHOICES)
    equipment = models.CharField(max_length=20, choices=EQUIPMENT_CHOICES, default='none')
    tracking = models.CharField(max_length=20, choices=TRACKING_CHOICES, default='weight_reps')
    created_at = models.DateTimeField(auto_now_add=True)

    objects = VisibleToQuerySet.as_manager()

    class Meta:
        ordering = ['name']
        constraints = [
            models.UniqueConstraint(Lower('name'), F('owner'), name='unique_exercise_name_per_owner'),
            models.UniqueConstraint(
                Lower('name'), condition=Q(owner__isnull=True), name='unique_catalog_exercise_name'
            ),
        ]

    def __str__(self):
        return self.name

    @property
    def is_custom(self):
        return self.owner_id is not None


class WorkoutTemplate(models.Model):
    owner = models.ForeignKey(
        User, null=True, blank=True, on_delete=models.CASCADE, related_name='workout_templates'
    )  # null: one of the built-in examples
    name = models.CharField(max_length=80)
    description = models.CharField(max_length=200, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    objects = VisibleToQuerySet.as_manager()

    class Meta:
        ordering = ['name']
        constraints = [
            models.UniqueConstraint(Lower('name'), F('owner'), name='unique_template_name_per_owner'),
            models.UniqueConstraint(
                Lower('name'), condition=Q(owner__isnull=True), name='unique_example_template_name'
            ),
        ]

    def __str__(self):
        return self.name

    @property
    def is_example(self):
        return self.owner_id is None


class TemplateExercise(models.Model):
    template = models.ForeignKey(WorkoutTemplate, on_delete=models.CASCADE, related_name='items')
    # Deleting a custom exercise takes it out of the user's templates; logged history keeps it (PROTECT below).
    exercise = models.ForeignKey(Exercise, on_delete=models.CASCADE, related_name='+')
    position = models.PositiveSmallIntegerField(default=0)
    target_sets = models.PositiveSmallIntegerField(default=3)
    target_reps = models.PositiveSmallIntegerField(default=10)  # seconds for exercises tracked by time

    class Meta:
        ordering = ['position', 'id']

    def __str__(self):
        return f'{self.template}: {self.exercise}'


class WorkoutSession(models.Model):
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name='workout_sessions')
    name = models.CharField(max_length=80)
    template = models.ForeignKey(WorkoutTemplate, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    started_at = models.DateTimeField(default=timezone.now)
    finished_at = models.DateTimeField(null=True, blank=True)  # null while the workout is in progress
    notes = models.TextField(max_length=1000, blank=True)

    class Meta:
        ordering = ['-started_at', '-id']
        constraints = [
            # One workout in progress at a time, enforced by the database so two quick "Start" taps can't make two.
            models.UniqueConstraint(
                fields=['user'], condition=Q(finished_at__isnull=True), name='one_active_workout_per_user'
            ),
        ]
        indexes = [models.Index(fields=['user', '-started_at'], name='workout_user_started')]

    def __str__(self):
        return f'{self.user.username}: {self.name} ({self.started_at:%Y-%m-%d})'

    @property
    def is_active(self):
        return self.finished_at is None

    @property
    def duration(self):
        end = self.finished_at or timezone.now()
        return end - self.started_at


class SessionExercise(models.Model):
    """One exercise within a logged workout."""

    session = models.ForeignKey(WorkoutSession, on_delete=models.CASCADE, related_name='entries')
    exercise = models.ForeignKey(Exercise, on_delete=models.PROTECT, related_name='+')
    position = models.PositiveSmallIntegerField(default=0)
    rest_seconds = models.PositiveSmallIntegerField(default=DEFAULT_REST_SECONDS)

    class Meta:
        ordering = ['position', 'id']

    def __str__(self):
        return f'{self.session}: {self.exercise}'


class ExerciseSet(models.Model):
    entry = models.ForeignKey(SessionExercise, on_delete=models.CASCADE, related_name='sets')
    position = models.PositiveSmallIntegerField(default=0)
    weight = models.DecimalField(max_digits=6, decimal_places=2, null=True, blank=True)  # pounds
    reps = models.PositiveSmallIntegerField(null=True, blank=True)
    seconds = models.PositiveIntegerField(null=True, blank=True)
    completed = models.BooleanField(default=False)

    class Meta:
        ordering = ['position', 'id']

    def __str__(self):
        return f'{self.entry} set {self.position + 1}'

    @property
    def volume(self):
        """Pounds moved: weight x reps for a completed weighted set, else 0."""
        if self.completed and self.weight and self.reps:
            return self.weight * self.reps
        return 0
