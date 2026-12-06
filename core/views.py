from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import Http404
from django.shortcuts import redirect, render
from django.utils import timezone
from django.views.decorators.http import require_GET, require_POST

from . import onboarding as wizard
from .forms import ProfileSettingsForm
from .models import UserProfile


def home(request):
    """The landing page: what FitPro does, for visitors and signed-in users alike."""
    return render(request, 'core/home.html')


def _profile(request):
    profile, _ = UserProfile.objects.get_or_create(user=request.user)
    return profile


def _active_draft(request, profile):
    """The wizard's draft, starting one for a user who hasn't onboarded. None means "send them to the dashboard"."""
    draft = wizard.get_draft(request.session)
    if profile.onboarding_completed:
        # A finished user only sees the wizard after choosing "Redo onboarding" on their profile.
        return draft if draft and draft.get('redo') else None
    return draft or wizard.start_draft(request.session)


def _step_list(draft, current_slug):
    first_open = wizard.first_unanswered_step(draft)
    reachable_until = wizard.STEPS.index(first_open) if first_open else len(wizard.STEPS)
    return [
        {
            'step': step,
            'current': step.slug == current_slug,
            'answered': wizard.step_is_answered(draft, step),
            'reachable': index <= reachable_until,
        }
        for index, step in enumerate(wizard.STEPS)
    ]


@login_required
@require_GET
def onboarding(request):
    """Start or resume the onboarding wizard at the first unanswered question."""
    profile = _profile(request)
    draft = _active_draft(request, profile)
    if draft is None:
        return redirect('dashboard')
    step = wizard.first_unanswered_step(draft)
    return redirect('onboarding_step', step.slug) if step else redirect('onboarding_review')


@login_required
def onboarding_step(request, step):
    """One question of the wizard. A valid answer is kept in the session and the next question is shown."""
    current = wizard.STEPS_BY_SLUG.get(step)
    if current is None:
        raise Http404('No such onboarding step.')
    profile = _profile(request)
    draft = _active_draft(request, profile)
    if draft is None:
        return redirect('dashboard')
    # Steps are answered in order; jumping ahead lands on the first one still open.
    first_open = wizard.first_unanswered_step(draft)
    if first_open and wizard.STEPS.index(current) > wizard.STEPS.index(first_open):
        return redirect('onboarding_step', first_open.slug)

    index = wizard.STEPS.index(current)
    # An empty POST (nothing ticked) is still a submission, so test the method rather than the data.
    data = request.POST if request.method == 'POST' else None
    form = current.form_class(data, initial=wizard.step_initial(draft, current))
    if request.method == 'POST' and form.is_valid():
        wizard.save_step_answers(request.session, draft, current, form.cleaned_data)
        upcoming = wizard.first_unanswered_step(draft)
        return redirect('onboarding_step', upcoming.slug) if upcoming else redirect('onboarding_review')
    return render(
        request,
        'core/onboarding/step.html',
        {
            'form': form,
            'step': current,
            'number': index + 1,
            'total': len(wizard.STEPS),
            'previous': wizard.STEPS[index - 1] if index else None,
            'is_last': index == len(wizard.STEPS) - 1,
            'step_list': _step_list(draft, current.slug),
            'redo': draft.get('redo', False),
        },
    )


@login_required
def onboarding_review(request):
    """Every answer on one screen. Finishing re-checks them all and saves the profile in one write."""
    profile = _profile(request)
    draft = _active_draft(request, profile)
    if draft is None:
        return redirect('dashboard')
    open_step = wizard.first_unanswered_step(draft)
    if open_step:
        return redirect('onboarding_step', open_step.slug)

    # Check every answer before showing or saving anything. Each step was checked when it was answered, so only a
    # tampered or outdated session fails here; its broken answer is cleared and asked again instead of erroring.
    form = wizard.full_form(draft, profile)
    if not form.is_valid():
        bad_step = wizard.step_for_field(next(iter(form.errors)))
        for name in bad_step.fields:
            draft['answers'].pop(name, None)
        request.session[wizard.SESSION_KEY] = draft
        messages.error(request, 'Please answer this question again.')
        return redirect('onboarding_step', bad_step.slug)

    redo = bool(draft.get('redo'))
    if request.method == 'POST':
        profile = form.save(commit=False)
        profile.onboarding_completed = True
        profile.save()
        wizard.clear_draft(request.session)
        if redo:
            messages.success(
                request, 'Your settings are updated. Your workout plan and macro targets use them from next week.'
            )
        else:
            messages.success(request, "You're all set! Here's your dashboard.")
        return redirect('dashboard')

    return render(
        request,
        'core/onboarding/review.html',
        {
            'rows': wizard.review_rows(form.cleaned_data),
            'last_step': wizard.STEPS[-1],
            'total': len(wizard.STEPS),
            'number': None,
            'step_list': _step_list(draft, None),
            'redo': redo,
        },
    )


@login_required
@require_POST
def onboarding_restart(request):
    """Start the wizard over with no answers. A finished user keeps their settings until they finish the new run."""
    profile = _profile(request)
    wizard.start_draft(request.session, redo=profile.onboarding_completed)
    return redirect('onboarding_step', wizard.STEPS[0].slug)


@login_required
@require_POST
def onboarding_cancel(request):
    """Leave a redo without changing anything."""
    wizard.clear_draft(request.session)
    profile = _profile(request)
    if not profile.onboarding_completed:
        return redirect('onboarding')
    messages.info(request, 'Onboarding cancelled. Your settings are unchanged.')
    return redirect('user_profile')


def _greeting(now):
    if now.hour < 12:
        return 'Good morning'
    return 'Good afternoon' if now.hour < 18 else 'Good evening'


def _encouragement(week, has_history):
    if not has_history:
        return 'Your first workout is the hardest one. Let\u2019s get it logged.'
    if week.planned and week.completed >= week.planned:
        return 'You hit every planned workout this week. Outstanding!'
    if week.completed:
        left = week.planned - week.completed
        return f'{left} workout{"s" if left != 1 else ""} to go this week. Keep it up!'
    return 'A new week and a fresh start. Your first workout of the week is waiting.'


@login_required
def dashboard(request):
    """The progress dashboard (story D-10, ADR-022): this week, weekly volume, streaks, bests, and every feature.

    Sends users who haven't onboarded back to the questionnaire. Reads only saved data, never generating a plan.
    """
    from plans.generator import SPLIT_LABELS
    from plans.models import WeeklyPlan
    from workouts import services as workout_services
    from workouts import stats
    from workouts.models import WorkoutSession

    profile = _profile(request)
    if not profile.onboarding_completed:
        return redirect('onboarding')
    user = request.user
    now = timezone.localtime()
    today = now.date()
    points = stats.weekly_volume(user, today)
    week = stats.this_week(user, profile, today)
    totals = stats.totals(user)
    change = stats.change_percent(points[-1].volume, points[-2].volume)
    plan = WeeklyPlan.objects.filter(user=user, week_start=stats.monday_of(today)).first()
    plan_data = plan.data if plan else {}
    today_day = (plan_data.get('days') or [{}] * 7)[today.weekday()] if plan_data.get('days') else {}
    recent = WorkoutSession.objects.filter(user=user, finished_at__isnull=False)[:3]
    return render(
        request,
        'core/dashboard.html',
        {
            'profile': profile,
            'today': today,
            'today_index': today.weekday(),
            'greeting': _greeting(now),
            'encouragement': _encouragement(week, totals['workouts'] > 0),
            'has_history': totals['workouts'] > 0,
            'week': week,
            'streak': stats.week_streak(user, today),
            'totals': totals,
            'points': points,
            'chart': stats.volume_chart(points),
            'this_volume': points[-1].volume,
            'change': change,
            'change_abs': abs(change) if change is not None else None,
            'records': stats.personal_records(user, today),
            'recent': [(session, workout_services.session_summary(session)) for session in recent],
            'active': workout_services.active_session(user),
            'today_plan': today_day if today_day.get('exercises') else None,
            'macros': plan_data.get('macros') or None,
            'split_label': SPLIT_LABELS.get(plan_data.get('split', '')),
        },
    )


@login_required
def user_profile_view(request):
    """The signed-in user's own profile only: plans and history are private."""
    return render(request, 'core/display_user_info.html', {'profile': _profile(request)})


@login_required
def edit_profile(request):
    """Change the onboarding answers directly, all on one page."""
    profile = _profile(request)
    if not profile.onboarding_completed:
        return redirect('onboarding')
    form = ProfileSettingsForm(request.POST if request.method == 'POST' else None, instance=profile)
    if request.method == 'POST' and form.is_valid():
        form.save()
        messages.success(
            request, 'Your settings are saved. Your workout plan and macro targets use them from next week.'
        )
        return redirect('user_profile')
    return render(request, 'core/profile_edit.html', {'form': form})
