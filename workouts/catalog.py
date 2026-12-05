"""The built-in exercise catalog and example templates (story D-9).

Kept in code rather than a data migration, so adding an exercise is a one-line change. `sync_catalog()` runs after
every `migrate` (see `WorkoutsConfig.ready`), the same pattern as the recipe catalog (ADR-008): rows are matched by
name and updated in place, so CI, tests, local databases and the production migrate Job all have the current list.
Built-in rows that are no longer listed are left alone, because logged workouts may still point at them.

Every exercise the weekly plan generator can prescribe (plans/generator.py) is in the catalog under the same name,
so "Log today's workout" can fill a session from the plan.
"""

from django.db import transaction

# (name, category, equipment, tracking)
EXERCISES = [
    # Legs
    ('Barbell Back Squat', 'legs', 'barbell', 'weight_reps'),
    ('Leg Press', 'legs', 'machines', 'weight_reps'),
    ('Goblet Squat', 'legs', 'dumbbells', 'weight_reps'),
    ('Banded Squat', 'legs', 'bands', 'reps'),
    ('Bodyweight Squat', 'legs', 'none', 'reps'),
    ('Romanian Deadlift', 'legs', 'barbell', 'weight_reps'),
    ('Dumbbell Romanian Deadlift', 'legs', 'dumbbells', 'weight_reps'),
    ('Banded Good Morning', 'legs', 'bands', 'reps'),
    ('Glute Bridge', 'legs', 'none', 'reps'),
    ('Dumbbell Walking Lunge', 'legs', 'dumbbells', 'weight_reps'),
    ('Barbell Reverse Lunge', 'legs', 'barbell', 'weight_reps'),
    ('Banded Split Squat', 'legs', 'bands', 'reps'),
    ('Reverse Lunge', 'legs', 'none', 'reps'),
    ('Deadlift', 'legs', 'barbell', 'weight_reps'),
    ('Bulgarian Split Squat', 'legs', 'dumbbells', 'weight_reps'),
    ('Barbell Hip Thrust', 'legs', 'barbell', 'weight_reps'),
    ('Leg Curl', 'legs', 'machines', 'weight_reps'),
    ('Leg Extension', 'legs', 'machines', 'weight_reps'),
    ('Calf Raise', 'legs', 'none', 'reps'),
    # Chest
    ('Barbell Bench Press', 'chest', 'barbell', 'weight_reps'),
    ('Machine Chest Press', 'chest', 'machines', 'weight_reps'),
    ('Dumbbell Bench Press', 'chest', 'dumbbells', 'weight_reps'),
    ('Banded Chest Press', 'chest', 'bands', 'reps'),
    ('Push-Up', 'chest', 'none', 'reps'),
    ('Incline Dumbbell Press', 'chest', 'dumbbells', 'weight_reps'),
    ('Dumbbell Fly', 'chest', 'dumbbells', 'weight_reps'),
    ('Cable Fly', 'chest', 'machines', 'weight_reps'),
    # Shoulders
    ('Barbell Overhead Press', 'shoulders', 'barbell', 'weight_reps'),
    ('Machine Shoulder Press', 'shoulders', 'machines', 'weight_reps'),
    ('Dumbbell Shoulder Press', 'shoulders', 'dumbbells', 'weight_reps'),
    ('Banded Overhead Press', 'shoulders', 'bands', 'reps'),
    ('Pike Push-Up', 'shoulders', 'none', 'reps'),
    ('Lateral Raise', 'shoulders', 'dumbbells', 'weight_reps'),
    ('Rear Delt Fly', 'shoulders', 'dumbbells', 'weight_reps'),
    ('Face Pull', 'shoulders', 'machines', 'weight_reps'),
    # Back
    ('Barbell Bent-Over Row', 'back', 'barbell', 'weight_reps'),
    ('Seated Cable Row', 'back', 'machines', 'weight_reps'),
    ('One-Arm Dumbbell Row', 'back', 'dumbbells', 'weight_reps'),
    ('Banded Row', 'back', 'bands', 'reps'),
    ('Prone Y-T Raise', 'back', 'none', 'reps'),
    ('Lat Pulldown', 'back', 'machines', 'weight_reps'),
    ('Banded Lat Pulldown', 'back', 'bands', 'reps'),
    ('Dumbbell Pullover', 'back', 'dumbbells', 'weight_reps'),
    ('Superman Hold', 'back', 'none', 'time'),
    ('Assisted Pull-Up', 'back', 'machines', 'weight_reps'),
    # Arms
    ('Close-Grip Bench Press', 'arms', 'barbell', 'weight_reps'),
    ('Cable Triceps Pressdown', 'arms', 'machines', 'weight_reps'),
    ('Dumbbell Overhead Triceps Extension', 'arms', 'dumbbells', 'weight_reps'),
    ('Banded Triceps Pressdown', 'arms', 'bands', 'reps'),
    ('Diamond Push-Up', 'arms', 'none', 'reps'),
    ('Barbell Curl', 'arms', 'barbell', 'weight_reps'),
    ('Cable Biceps Curl', 'arms', 'machines', 'weight_reps'),
    ('Dumbbell Curl', 'arms', 'dumbbells', 'weight_reps'),
    ('Hammer Curl', 'arms', 'dumbbells', 'weight_reps'),
    ('Banded Curl', 'arms', 'bands', 'reps'),
    ('Towel Isometric Curl', 'arms', 'none', 'time'),
    ('Bench Dip', 'arms', 'none', 'reps'),
    # Core
    ('Plank', 'core', 'none', 'time'),
    ('Side Plank', 'core', 'none', 'time'),
    ('Crunch', 'core', 'none', 'reps'),
    ('Dead Bug', 'core', 'none', 'reps'),
    ('Russian Twist', 'core', 'none', 'reps'),
    # Cardio and full body
    ('Treadmill or Bike Intervals', 'cardio', 'cardio', 'time'),
    ('Brisk Walk or Jog', 'cardio', 'none', 'time'),
    ('Rowing Machine', 'cardio', 'cardio', 'time'),
    ('Jumping Jacks', 'cardio', 'none', 'time'),
    ('Mountain Climber', 'full_body', 'none', 'time'),
    ('Burpee', 'full_body', 'none', 'reps'),
    ('Kettlebell Swing', 'full_body', 'dumbbells', 'weight_reps'),
]

# The three example templates every user can start from or copy: (name, description, [(exercise, sets, reps)]).
TEMPLATES = [
    (
        'Push Day',
        'Chest, shoulders, and triceps.',
        [
            ('Barbell Bench Press', 4, 8),
            ('Dumbbell Shoulder Press', 3, 10),
            ('Incline Dumbbell Press', 3, 10),
            ('Lateral Raise', 3, 12),
            ('Cable Triceps Pressdown', 3, 12),
        ],
    ),
    (
        'Pull Day',
        'Back, rear shoulders, and biceps.',
        [
            ('Lat Pulldown', 4, 10),
            ('Barbell Bent-Over Row', 3, 8),
            ('Seated Cable Row', 3, 10),
            ('Face Pull', 3, 15),
            ('Dumbbell Curl', 3, 12),
        ],
    ),
    (
        'Leg Day',
        'Quads, hamstrings, glutes, calves, and core.',
        [
            ('Barbell Back Squat', 4, 8),
            ('Romanian Deadlift', 3, 10),
            ('Leg Press', 3, 12),
            ('Leg Curl', 3, 12),
            ('Calf Raise', 3, 15),
            ('Plank', 3, 45),
        ],
    ),
]


def sync_catalog():
    """Create or update the built-in exercises and example templates. Safe to run any number of times."""
    from .models import Exercise, TemplateExercise, WorkoutTemplate

    with transaction.atomic():
        by_name = {}
        for name, category, equipment, tracking in EXERCISES:
            exercise = Exercise.objects.filter(owner__isnull=True, name__iexact=name).first()
            if exercise is None:
                exercise = Exercise(owner=None)
            exercise.name, exercise.category, exercise.equipment, exercise.tracking = (
                name,
                category,
                equipment,
                tracking,
            )
            exercise.save()
            by_name[name] = exercise

        for name, description, items in TEMPLATES:
            template, _ = WorkoutTemplate.objects.get_or_create(
                owner=None, name=name, defaults={'description': description}
            )
            template.description = description
            template.save()
            template.items.all().delete()
            TemplateExercise.objects.bulk_create(
                TemplateExercise(
                    template=template, exercise=by_name[exercise], position=index, target_sets=sets, target_reps=reps
                )
                for index, (exercise, sets, reps) in enumerate(items)
            )
    return len(EXERCISES), len(TEMPLATES)
