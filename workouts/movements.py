"""Which catalog exercises can fill each movement of the weekly plan (ADR-023). No Django imports.

`plans/generator.py` decides which movements a workout covers ("squat", "push", ...); these pools say which
exercises from data/exercise_catalog.json can stand in for each one, and what equipment each needs (an onboarding
key from core.models.EQUIPMENT_CHOICES). They are picked by hand: the catalog's own fields can't tell a squat from a
squat jump or a stretch, and a plan has to be safe to follow.

Every movement has at least one 'none' (bodyweight) option whose steps need nothing but a towel or something sturdy to
hold (no bar, handles or weights), so anyone can get a plan, and an exercise appears in
one movement only, so an exercise name always says which movement it covers. `test_movements` checks both, and that
every id is in the catalog file.
"""

from .exercise_data import name_of

# movement -> [(equipment needed, catalog id)], strongest preference first within each kind of equipment.
POOLS: dict[str, list[tuple[str, str]]] = {
    'squat': [
        ('barbell', '0043'),  # barbell full squat
        ('barbell', '0042'),  # barbell front squat
        ('machines', '0739'),  # sled 45° leg press
        ('machines', '0743'),  # sled hack squat
        ('machines', '0770'),  # smith squat
        ('dumbbells', '1760'),  # dumbbell goblet squat
        ('dumbbells', '0413'),  # dumbbell squat
        ('bands', '1004'),  # band squat
        ('none', '3132'),  # potty squat with support
        ('none', '3769'),  # curtsey squat
    ],
    'hinge': [
        # No conventional deadlift: endurance plans prescribe 15-20 reps, too many for one (PR review).
        ('barbell', '0085'),  # barbell romanian deadlift
        ('barbell', '1409'),  # barbell glute bridge
        ('machines', '0578'),  # lever deadlift
        ('machines', '0573'),  # lever back extension
        ('dumbbells', '1459'),  # dumbbell romanian deadlift
        ('dumbbells', '0432'),  # dumbbell stiff leg deadlift
        ('bands', '1009'),  # band stiff leg deadlift
        ('bands', '0991'),  # band pull through
        ('none', '3013'),  # low glute bridge on floor
        ('none', '3561'),  # glute bridge march
    ],
    'push': [
        ('barbell', '0025'),  # barbell bench press
        ('barbell', '0047'),  # barbell incline bench press
        ('machines', '0577'),  # lever chest press
        ('machines', '2144'),  # cable seated chest press
        ('machines', '1299'),  # lever incline chest press
        ('dumbbells', '0289'),  # dumbbell bench press
        ('dumbbells', '0314'),  # dumbbell incline bench press
        ('bands', '1254'),  # band bench press
        ('bands', '3124'),  # resistance band seated chest press
        ('none', '0662'),  # push-up
        ('none', '0493'),  # incline push-up
        ('none', '1311'),  # wide hand push up
    ],
    'overhead': [
        ('barbell', '0091'),  # barbell seated overhead press
        ('barbell', '1456'),  # barbell standing close grip military press
        ('machines', '0603'),  # lever shoulder press
        ('machines', '0219'),  # cable shoulder press
        ('dumbbells', '0405'),  # dumbbell seated shoulder press
        ('dumbbells', '0426'),  # dumbbell standing overhead press
        ('dumbbells', '2137'),  # dumbbell arnold press
        ('bands', '0997'),  # band shoulder press
        ('bands', '3122'),  # resistance band seated shoulder press
        ('none', '3662'),  # pike-to-cobra push-up
        ('none', '0699'),  # shoulder tap push-up
    ],
    'row': [
        ('barbell', '0027'),  # barbell bent over row
        ('barbell', '3017'),  # barbell pendlay row
        ('machines', '0861'),  # cable seated row
        ('machines', '1350'),  # lever seated row
        ('dumbbells', '0292'),  # dumbbell one arm bent-over row
        ('dumbbells', '0293'),  # dumbbell bent over row
        ('bands', '3144'),  # resistance band seated straight back row
        ('bands', '0988'),  # band one arm standing low row
        ('none', '3165'),  # bodyweight standing row (with towel)
        ('none', '3161'),  # bodyweight standing one arm row (with towel)
    ],
    'pulldown': [
        ('machines', '0150'),  # cable bar lateral pulldown
        ('machines', '2616'),  # cable lateral pulldown with v-bar
        ('machines', '0017'),  # assisted pull-up
        ('dumbbells', '0375'),  # dumbbell pullover
        ('bands', '0974'),  # band close-grip pulldown
        ('bands', '1013'),  # band underhand pulldown
        ('none', '3168'),  # bodyweight squatting row (holding a sturdy object)
        ('none', '3167'),  # bodyweight squatting row (with towel)
    ],
    'lunge': [
        ('dumbbells', '0336'),  # dumbbell lunge
        ('dumbbells', '0381'),  # dumbbell rear lunge
        ('dumbbells', '0431'),  # dumbbell step-up
        ('barbell', '0078'),  # barbell rear lunge
        ('barbell', '0054'),  # barbell lunge
        ('machines', '0768'),  # smith single leg split squat
        ('bands', '1001'),  # band single leg split squat
        ('bands', '1008'),  # band step-up
        ('none', '1460'),  # walking lunge
        ('none', '2368'),  # split squats
    ],
    'triceps': [
        ('barbell', '0030'),  # barbell close-grip bench press
        ('barbell', '0060'),  # barbell lying triceps extension skull crusher
        ('machines', '0201'),  # cable pushdown
        ('machines', '0194'),  # cable overhead triceps extension (rope attachment)
        ('dumbbells', '0430'),  # dumbbell standing triceps extension
        ('dumbbells', '0333'),  # dumbbell kickback
        ('bands', '0998'),  # band side triceps extension
        ('bands', '0975'),  # band close-grip push-up
        ('none', '0283'),  # diamond push-up
        ('none', '1399'),  # bench dip on floor
    ],
    'biceps': [
        ('barbell', '0031'),  # barbell curl
        ('barbell', '0447'),  # ez barbell curl
        ('machines', '0868'),  # cable curl
        ('machines', '0195'),  # cable preacher curl
        ('dumbbells', '0294'),  # dumbbell biceps curl
        ('dumbbells', '0313'),  # dumbbell hammer curl
        ('bands', '0968'),  # band alternating biceps curl
        ('bands', '3123'),  # resistance band seated biceps curl
        ('none', '1769'),  # bodyweight side lying biceps curl
    ],
    'core': [
        ('machines', '0175'),  # cable kneeling crunch
        ('bands', '0972'),  # band bicycle crunch
        ('none', '0464'),  # front plank with twist
        ('none', '3665'),  # power point plank
        ('none', '0276'),  # dead bug
        ('none', '0687'),  # russian twist
    ],
    'cardio': [
        ('cardio', '3666'),  # walking on incline treadmill
        ('cardio', '2138'),  # stationary bike run v. 3
        ('cardio', '2141'),  # walk elliptical cross trainer
        ('cardio', '2311'),  # walking on stepmill
        ('none', '0685'),  # run
        ('none', '3656'),  # short stride run
    ],
}


# Movements whose bodyweight options stay on offer whatever equipment someone has: planks and dead bugs are core work
# for everyone, and the only equipped core options are a cable crunch and a band crunch.
BODYWEIGHT_ALWAYS = {'core'}


def options(movement: str, equipment) -> list[tuple[str, str]]:
    """[(catalog id, name)] someone with `equipment` can do for `movement`, best first.

    Exercises that use their equipment come first; bodyweight ones only when they have nothing that fits (or the
    movement is in BODYWEIGHT_ALWAYS), so a lifter with dumbbells isn't given push-ups.
    """
    have = set(equipment or [])
    pool = POOLS[movement]
    equipped = [source_id for required, source_id in pool if required != 'none' and required in have]
    bodyweight = [source_id for required, source_id in pool if required == 'none']
    chosen = equipped + bodyweight if movement in BODYWEIGHT_ALWAYS or not equipped else equipped
    return [(source_id, name_of(source_id)) for source_id in chosen]


def everything(equipment) -> dict[str, tuple[str, str]]:
    """{name: (catalog id, movement)} for every exercise `options()` offers someone with `equipment`.

    The AI trainer chooses from this, so its plans follow the same rule as the rule-based plan (PR review): no
    bodyweight stand-in for a movement the user has equipment for.
    """
    return {name: (source_id, movement) for movement in POOLS for source_id, name in options(movement, equipment)}


def movement_of() -> dict[str, str]:
    """{name: movement} for every pooled exercise."""
    return {name_of(source_id): movement for movement, pool in POOLS.items() for _, source_id in pool}


def id_of() -> dict[str, str]:
    """{name: catalog id} for every pooled exercise."""
    return {name_of(source_id): source_id for pool in POOLS.values() for _, source_id in pool}
