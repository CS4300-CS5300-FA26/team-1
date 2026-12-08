"""Workout logging pages (story D-9, ADR-021).

Every view needs a login, and every row is looked up through the signed-in user (`_owned_*`), so another user's
session, set, exercise or template is a 404, never a 403 that confirms it exists. Changes are POST-only and
CSRF-protected. Discarding or deleting something asks first: the request must carry confirmed=yes, which the
confirmation dialog (JavaScript) or the confirmation page (no JavaScript) adds.
"""

from datetime import timedelta
from urllib.parse import urlencode

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db import IntegrityError, transaction
from django.db.models import Count, Prefetch, ProtectedError, Q
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from accounts import throttle
from core.models import UserProfile
from plans.models import WeeklyPlan
from plans.services import week_start_for
from plans.starter import starter_plan
from plans.views import WORKOUT_MUSIC_SESSION_KEY as TODAY_MUSIC_SESSION_KEY
from spotify import config as spotify_config
from spotify import services as spotify_services

from . import services
from .catalog import SOURCE_NOTICE
from .forms import (
    ExerciseForm,
    GenerateTemplateForm,
    RestForm,
    SaveAsTemplateForm,
    SessionDetailsForm,
    SetForm,
    TemplateForm,
    TemplateItemForm,
    rest_label,
)
from .models import (
    CATEGORY_CHOICES,
    EXERCISE_EQUIPMENT_CHOICES,
    REST_CHOICES,
    Exercise,
    ExerciseSet,
    SessionExercise,
    TemplateExercise,
    WorkoutSession,
    WorkoutTemplate,
)

HISTORY_PAGE_SIZE = 20
# What happened to the music for the workout just started, shown on its logger. Holds the workout's id so the
# result never shows on a different workout.
WORKOUT_MUSIC_SESSION_KEY = 'logger_music'


# --- Lookups that only ever find the signed-in user's rows -------------------------------------


def _owned_session(request, pk):
    return get_object_or_404(WorkoutSession, pk=pk, user=request.user)


def _owned_entry(request, pk):
    return get_object_or_404(
        SessionExercise.objects.select_related('session', 'exercise'), pk=pk, session__user=request.user
    )


def _owned_set(request, pk):
    return get_object_or_404(
        ExerciseSet.objects.select_related('entry__session', 'entry__exercise'),
        pk=pk,
        entry__session__user=request.user,
    )


def _own_template(request, pk):
    return get_object_or_404(WorkoutTemplate, pk=pk, owner=request.user)


def _visible_template(request, pk):
    return get_object_or_404(WorkoutTemplate.objects.visible_to(request.user), pk=pk)


def _own_exercise(request, pk):
    return get_object_or_404(Exercise, pk=pk, owner=request.user)


def _visible_exercise(request, pk):
    return get_object_or_404(Exercise.objects.visible_to(request.user), pk=pk)


def _wants_json(request):
    return 'application/json' in request.headers.get('Accept', '')


def _error_text(form):
    return ' '.join(str(error) for errors in form.errors.values() for error in errors)


def _save_named(form, instance, message):
    """Save a row whose name must be unique for its owner, turning a lost race into a form error.

    The form's name check runs before the write, so a concurrent request can take the name in between; the database's
    unique index then refuses this save. The user sees the same message the check gives, not a 500 (PR #72 review).
    """
    try:
        with transaction.atomic():
            instance.save()
    except IntegrityError:
        form.add_error('name', message)
        return False
    return True


EXERCISE_NAME_TAKEN = 'You already have an exercise with this name.'
TEMPLATE_NAME_TAKEN = 'You already have a template with this name.'


def _confirmed(request):
    return request.POST.get('confirmed') == 'yes'


def _session_url(session, entry=None, edit=False):
    url = reverse('workout_session', args=[session.pk])
    if edit:
        url += '?edit=1'
    return f'{url}#entry-{entry.pk}' if entry else url


def _back_to_session(entry_or_session, edit=None):
    session = getattr(entry_or_session, 'session', entry_or_session)
    entry = entry_or_session if isinstance(entry_or_session, SessionExercise) else None
    return redirect(_session_url(session, entry, edit=not session.is_active if edit is None else edit))


def _confirm_page(request, *, title, message, action, confirm_label, cancel_url):
    """The no-JavaScript "are you sure?" step. Its form posts back with confirmed=yes."""
    return render(
        request,
        'workouts/confirm.html',
        {
            'title': title,
            'message': message,
            'action': action,
            'confirm_label': confirm_label,
            'cancel_url': cancel_url,
        },
    )


def _todays_plan_day(user):
    """Today's day from the saved weekly plan, without generating one (that can call the AI trainer)."""
    today = timezone.localdate()
    plan = WeeklyPlan.objects.filter(user=user, week_start=today - timedelta(days=today.weekday())).first()
    if not plan:
        return None
    days = plan.data.get('days') or []
    day = days[today.weekday()] if len(days) > today.weekday() else None
    return day if day and day.get('exercises') else None


# --- Hub and history ---------------------------------------------------------------------------


@login_required
def hub(request):
    """Start a workout (empty, from a template, or from today's plan), resume one, or look back."""
    templates = (
        WorkoutTemplate.objects.visible_to(request.user)
        .annotate(exercise_count=Count('items'))
        .prefetch_related(Prefetch('items', queryset=TemplateExercise.objects.select_related('exercise')))
    )
    recent = WorkoutSession.objects.filter(user=request.user, finished_at__isnull=False)[:5]
    return render(
        request,
        'workouts/hub.html',
        {
            'active': services.active_session(request.user),
            'my_templates': [t for t in templates if t.owner_id],
            'example_templates': [t for t in templates if not t.owner_id],
            'recent': [(session, services.session_summary(session)) for session in recent],
            'today': _todays_plan_day(request.user),
        },
    )


@login_required
def history(request):
    sessions = WorkoutSession.objects.filter(user=request.user, finished_at__isnull=False)
    page = Paginator(sessions, HISTORY_PAGE_SIZE).get_page(request.GET.get('page'))
    return render(
        request,
        'workouts/history.html',
        {'page': page, 'rows': [(session, services.session_summary(session)) for session in page]},
    )


# --- Starting and ending a workout -------------------------------------------------------------


def _start_music(request, session, todays_plan=False):
    """Play a Spotify playlist for a newly started workout. The workout has already started whatever Spotify says.

    For today's planned workout, music already playing from "Start today's workout" on Today's Workout is reused
    instead of being started again, and the result is shared back to that page so it doesn't offer to start it again.
    """
    today = timezone.localdate().isoformat()
    shared = request.session.get(TODAY_MUSIC_SESSION_KEY) if todays_plan else None
    if (
        isinstance(shared, dict)
        and shared.get('date') == today
        and shared.get('state') == spotify_services.MUSIC_PLAYING
    ):
        music = {key: shared.get(key, '') for key in ('state', 'message', 'playlist_name', 'playlist_url')}
    else:
        if spotify_config.is_configured():
            result = spotify_services.start_workout_music(request.user, session.name)
        else:
            result = spotify_services.WorkoutMusic(spotify_services.MUSIC_NOT_LINKED)
        music = result.as_dict()
        if todays_plan:
            request.session[TODAY_MUSIC_SESSION_KEY] = {**music, 'date': today}
    request.session[WORKOUT_MUSIC_SESSION_KEY] = {**music, 'session_id': session.pk}


def _start(request, name, **kwargs):
    if services.active_session(request.user) is None and throttle.acquire_workout_start(request.user.pk):
        messages.error(request, "You've started a lot of workouts in the last hour. Please try again later.")
        return redirect('workouts')
    session, created = services.start_session(request.user, name, **kwargs)
    if created:
        _start_music(request, session, todays_plan='plan_day' in kwargs)
    else:
        messages.info(request, 'You already have a workout in progress. Finish or cancel it to start another.')
    return redirect('workout_session', session.pk)


@login_required
@require_POST
def start(request):
    """Start an empty workout, or one filled from a template (`template` in the POST)."""
    template_id = request.POST.get('template')
    if template_id:
        if not template_id.isdigit():
            return redirect('workouts')
        template = _visible_template(request, int(template_id))
        return _start(request, template.name, template=template)
    return _start(request, 'Workout')


@login_required
@require_POST
def start_today(request):
    """Start today's workout from the weekly plan (the "Log this workout" button on Today's Workout).

    Reads the saved plan only: generating one can call the AI trainer, which this POST must never do before the
    start throttle is checked (PR #72 review). With no saved plan, it uses the starter plan, as Today's Workout does
    when generation fails.
    """
    profile, _ = UserProfile.objects.get_or_create(user=request.user)
    if not profile.onboarding_completed:
        return redirect('onboarding')
    today = timezone.localdate()
    saved = WeeklyPlan.objects.filter(user=request.user, week_start=week_start_for(today)).first()
    plan = saved.data if saved else starter_plan()
    days = plan.get('days') or []
    day = days[today.weekday()] if len(days) > today.weekday() else {'name': 'Rest', 'exercises': []}
    if not day.get('exercises'):
        messages.info(request, 'Today is a rest day in your plan. You can still start an empty workout.')
        return redirect('workouts')
    return _start(request, day['name'], plan_day=day)


@login_required
@require_POST
def finish(request, pk):
    session = _owned_session(request, pk)
    if not session.is_active:
        return redirect('workout_session', session.pk)
    try:
        summary = services.finish_session(session)
    except services.WorkoutError as error:
        messages.error(request, str(error))
        return redirect('workout_session', session.pk)
    messages.success(
        request,
        f'Workout saved: {summary.exercises} exercise{"s" if summary.exercises != 1 else ""}, '
        f'{summary.sets} set{"s" if summary.sets != 1 else ""}. Nice work!',
    )
    return redirect('workout_session', session.pk)


@login_required
@require_POST
def cancel(request, pk):
    """Discard the workout in progress and everything logged in it, after confirmation."""
    session = _owned_session(request, pk)
    if not session.is_active:
        return redirect('workout_session', session.pk)
    if not _confirmed(request):
        return _confirm_page(
            request,
            title='Cancel this workout?',
            message='Everything you logged in this workout will be discarded. This can’t be undone.',
            action=reverse('workout_cancel', args=[session.pk]),
            confirm_label='Discard workout',
            cancel_url=_session_url(session),
        )
    session.delete()
    messages.info(request, 'Workout cancelled. Nothing from it was saved.')
    return redirect('workouts')


@login_required
@require_POST
def delete(request, pk):
    """Delete a logged workout from history, after confirmation."""
    session = _owned_session(request, pk)
    if session.is_active:
        return redirect('workout_session', session.pk)
    if not _confirmed(request):
        return _confirm_page(
            request,
            title=f'Delete “{session.name}”?',
            message='This workout and all of its sets will be removed from your history. This can’t be undone.',
            action=reverse('workout_delete', args=[session.pk]),
            confirm_label='Delete workout',
            cancel_url=_session_url(session),
        )
    session.delete()
    messages.success(request, 'Workout deleted.')
    return redirect('workout_history')


# --- The logger -------------------------------------------------------------------------------


@login_required
def session_detail(request, pk):
    """The live logger for a workout in progress; a summary (or, with ?edit=1, the editor) for a finished one."""
    session = _owned_session(request, pk)
    editing = session.is_active or request.GET.get('edit') == '1'
    entries = list(
        session.entries.select_related('exercise').prefetch_related(
            Prefetch('sets', queryset=ExerciseSet.objects.order_by('position', 'id'))
        )
    )
    previous = services.previous_sets(session) if editing else {}
    blocks = []
    for entry in entries:
        last_time = previous.get(entry.id, [])
        rows = []
        for index, exercise_set in enumerate(entry.sets.all()):
            form = SetForm(
                instance=exercise_set,
                prefix=f'set-{exercise_set.pk}',
                tracking=entry.exercise.tracking,
                html_form=f'set-form-{exercise_set.pk}',
            )
            rows.append(
                {'set': exercise_set, 'form': form, 'number': index + 1, 'previous': _previous(last_time, index)}
            )
        blocks.append(
            {
                'entry': entry,
                'rows': rows,
                'rest_form': RestForm(initial={'rest_seconds': entry.rest_seconds}, prefix=f'rest-{entry.pk}'),
                'volume': sum((s.volume for s in entry.sets.all()), 0),
                'done_sets': sum(1 for s in entry.sets.all() if s.completed),
            }
        )
    details = SessionDetailsForm(
        instance=session,
        show_date=not session.is_active,
        initial={'date': timezone.localtime(session.started_at).date()},
    )
    music = request.session.get(WORKOUT_MUSIC_SESSION_KEY)
    if not session.is_active or not isinstance(music, dict) or music.get('session_id') != session.pk:
        music = None
    return render(
        request,
        'workouts/session.html',
        {
            'session': session,
            'editing': editing,
            'blocks': blocks,
            'summary': services.session_summary(session),
            'details_form': details,
            'save_template_form': SaveAsTemplateForm(initial={'name': session.name}),
            'rest_choices': [(seconds, rest_label(seconds)) for seconds in REST_CHOICES],
            'music': music,
            'spotify_configured': spotify_config.is_configured(),
        },
    )


def _previous(last_time, index):
    if index >= len(last_time):
        return None
    s = last_time[index]
    if s.seconds and not s.reps:
        return f'{s.seconds} s'
    if s.weight:
        return f'{s.weight.normalize():f} lb × {s.reps}'
    return f'{s.reps} reps' if s.reps else None


@login_required
@require_POST
def update_details(request, pk):
    session = _owned_session(request, pk)
    form = SessionDetailsForm(request.POST, instance=session, show_date=not session.is_active)
    if form.is_valid():
        session = form.save(commit=False)
        if 'date' in form.cleaned_data:
            if form.cleaned_data['date'] > timezone.localdate():
                messages.error(request, "A workout's date can't be in the future.")
                return _back_to_session(session)
            services.set_session_date(session, form.cleaned_data['date'])
        session.save()
        messages.success(request, 'Workout details saved.')
    else:
        messages.error(request, 'Check the workout name and date. ' + _error_text(form))
    return _back_to_session(session)


@login_required
def add_exercise(request, pk):
    """Pick an exercise from the catalog (and your own) to add to a workout."""
    session = _owned_session(request, pk)
    if request.method == 'POST':
        exercise_id = request.POST.get('exercise', '')
        if not exercise_id.isdigit():
            messages.error(request, 'Choose an exercise to add.')
            return redirect('workout_add_exercise', session.pk)
        exercise = _visible_exercise(request, int(exercise_id))
        try:
            entry = services.add_exercise(session, exercise)
        except services.WorkoutError as error:
            messages.error(request, str(error))
            return _back_to_session(session)
        return _back_to_session(entry)
    return render(
        request,
        'workouts/exercise_picker.html',
        {
            'session': session,
            'action': reverse('workout_add_exercise', args=[session.pk]),
            'back_url': _session_url(session, edit=not session.is_active),
            'back_label': session.name,
            **_catalog_context(request),
        },
    )


CATALOG_PAGE_SIZE = 40


def _catalog_context(request, exercises=None):
    """Search, muscle group and equipment filters plus paging, for the library and the pickers (plain GET links)."""
    query = request.GET.get('q', '').strip()[:80]
    category = request.GET.get('category', '')
    equipment = request.GET.get('equipment', '')
    exercises = Exercise.objects.visible_to(request.user) if exercises is None else exercises
    if query:
        exercises = exercises.filter(name__icontains=query)
    if category in dict(CATEGORY_CHOICES):
        exercises = exercises.filter(category=category)
    else:
        category = ''
    if equipment in dict(EXERCISE_EQUIPMENT_CHOICES):
        exercises = exercises.filter(equipment=equipment)
    else:
        equipment = ''
    page = Paginator(exercises.order_by('name', 'pk'), CATALOG_PAGE_SIZE).get_page(request.GET.get('page'))
    # The current filters, for links that keep them (filter chips and page links).
    keep = {key: value for key, value in (('q', query), ('equipment', equipment)) if value}
    return {
        'exercises': page.object_list,
        'page': page,
        'query': query,
        'category': category,
        'categories': CATEGORY_CHOICES,
        'equipment': equipment,
        'equipment_choices': EXERCISE_EQUIPMENT_CHOICES,
        'filter_query': urlencode(keep),
        'page_query': urlencode({**keep, **({'category': category} if category else {})}),
    }


@login_required
@require_POST
def remove_entry(request, pk):
    """Take an exercise and its sets out of a workout, after confirmation."""
    entry = _owned_entry(request, pk)
    session = entry.session
    if not _confirmed(request):
        return _confirm_page(
            request,
            title=f'Remove {entry.exercise.name}?',
            message='It and its sets will be removed from this workout.',
            action=reverse('workout_remove_entry', args=[entry.pk]),
            confirm_label='Remove exercise',
            cancel_url=_session_url(session, entry, edit=not session.is_active),
        )
    entry.delete()
    messages.info(request, f'{entry.exercise.name} removed from this workout.')
    return _back_to_session(session)


@login_required
@require_POST
def update_rest(request, pk):
    entry = _owned_entry(request, pk)
    form = RestForm(request.POST, prefix=f'rest-{entry.pk}')
    if form.is_valid():
        entry.rest_seconds = form.cleaned_data['rest_seconds']
        entry.save(update_fields=['rest_seconds'])
    if _wants_json(request):
        if not form.is_valid():
            return JsonResponse({'ok': False, 'error': 'Choose one of the listed rest times.'}, status=400)
        return JsonResponse({'ok': True, 'rest_seconds': entry.rest_seconds})
    return _back_to_session(entry)


@login_required
@require_POST
def add_set(request, pk):
    entry = _owned_entry(request, pk)
    try:
        services.add_set(entry)
    except services.WorkoutError as error:
        messages.error(request, str(error))
    return _back_to_session(entry)


@login_required
@require_POST
def update_set(request, pk):
    """Save one set. Answers JSON for the logger's script, and redirects back for a plain form post."""
    exercise_set = _owned_set(request, pk)
    entry = exercise_set.entry
    form = SetForm(
        request.POST, instance=exercise_set, prefix=f'set-{exercise_set.pk}', tracking=entry.exercise.tracking
    )
    valid = form.is_valid()
    if valid:
        form.save()
    if _wants_json(request):
        if not valid:
            return JsonResponse({'ok': False, 'errors': {k: list(v) for k, v in form.errors.items()}}, status=400)
        return JsonResponse(
            {
                'ok': True,
                'completed': exercise_set.completed,
                'rest_seconds': entry.rest_seconds if entry.session.is_active else 0,
            }
        )
    if not valid:
        messages.error(request, _error_text(form))
    return _back_to_session(entry)


@login_required
@require_POST
def delete_set(request, pk):
    exercise_set = _owned_set(request, pk)
    entry = exercise_set.entry
    exercise_set.delete()
    return _back_to_session(entry)


@login_required
@require_POST
def save_as_template(request, pk):
    session = _owned_session(request, pk)
    form = SaveAsTemplateForm(request.POST)
    if not form.is_valid() or not session.entries.exists():
        messages.error(request, 'Give the template a name, and add at least one exercise first.')
        return _back_to_session(session)
    try:
        template = services.template_from_session(request.user, session, form.cleaned_data['name'])
    except services.WorkoutError as error:
        messages.error(request, str(error))
        return _back_to_session(session)
    messages.success(request, f'Saved as the template “{template.name}”.')
    return redirect('workout_template', template.pk)


# --- Exercise library --------------------------------------------------------------------------


@login_required
def exercise_list(request):
    context = _catalog_context(request)
    context['my_count'] = Exercise.objects.filter(owner=request.user).count()
    return render(request, 'workouts/exercise_list.html', context)


@login_required
def exercise_detail(request, pk):
    """How to do an exercise: the catalog's muscles and steps (ADR-023), or the basics of one of your own."""
    exercise = get_object_or_404(Exercise.objects.filter(Q(owner__isnull=True) | Q(owner=request.user)), pk=pk)
    return render(request, 'workouts/exercise_detail.html', {'exercise': exercise, 'notice': SOURCE_NOTICE})


def _session_from_query(request):
    """The workout to add a new exercise to, if the user came from one (?session=<id>, theirs only)."""
    session_id = request.GET.get('session') or request.POST.get('session') or ''
    if session_id.isdigit():
        return WorkoutSession.objects.filter(pk=int(session_id), user=request.user).first()
    return None


def _template_from_query(request):
    """The template to add a new exercise to, if the user came from its picker (?template=<id>, theirs only)."""
    template_id = request.GET.get('template') or request.POST.get('template') or ''
    if template_id.isdigit():
        return WorkoutTemplate.objects.filter(pk=int(template_id), owner=request.user).first()
    return None


@login_required
def exercise_create(request):
    session = _session_from_query(request)
    template = None if session else _template_from_query(request)
    context = {'session': session, 'template': template, 'exercise': None}
    form = ExerciseForm(request.POST if request.method == 'POST' else None, user=request.user)
    if request.method == 'POST' and form.is_valid():
        exercise = form.save(commit=False)
        exercise.owner = request.user
        try:
            with transaction.atomic():  # the cap check locks the user until the exercise is saved
                services.check_can_create_exercise(request.user)
                saved = _save_named(form, exercise, EXERCISE_NAME_TAKEN)
        except services.WorkoutError as error:
            messages.error(request, str(error))
            return redirect('exercise_list')
        if not saved:
            return render(request, 'workouts/exercise_form.html', {'form': form, **context})
        if template is not None:
            try:
                services.add_template_item(template, exercise)
            except services.WorkoutError as error:
                messages.error(request, f'{exercise.name} was created, but not added: {error}')
            else:
                messages.success(request, f'{exercise.name} created and added to {template.name}.')
            return redirect('workout_template', template.pk)
        if session is not None:
            try:
                entry = services.add_exercise(session, exercise)
            except services.WorkoutError as error:
                messages.error(request, str(error))
                return _back_to_session(session)
            messages.success(request, f'{exercise.name} created and added to your workout.')
            return _back_to_session(entry)
        messages.success(request, f'{exercise.name} added to your exercises.')
        return redirect('exercise_list')
    return render(request, 'workouts/exercise_form.html', {'form': form, **context})


@login_required
def exercise_edit(request, pk):
    exercise = _own_exercise(request, pk)
    form = ExerciseForm(request.POST if request.method == 'POST' else None, instance=exercise, user=request.user)
    if request.method == 'POST' and form.is_valid() and _save_named(form, form.instance, EXERCISE_NAME_TAKEN):
        messages.success(request, f'{exercise.name} saved.')
        return redirect('exercise_list')
    return render(request, 'workouts/exercise_form.html', {'form': form, 'exercise': exercise, 'session': None})


@login_required
@require_POST
def exercise_delete(request, pk):
    exercise = _own_exercise(request, pk)
    if services.exercise_in_history(exercise):
        messages.error(request, f'{exercise.name} is in your workout history, so it can’t be deleted.')
        return redirect('exercise_list')
    if not _confirmed(request):
        return _confirm_page(
            request,
            title=f'Delete “{exercise.name}”?',
            message='It will also be removed from any of your templates that use it.',
            action=reverse('exercise_delete', args=[exercise.pk]),
            confirm_label='Delete exercise',
            cancel_url=reverse('exercise_list'),
        )
    try:
        exercise.delete()
    except ProtectedError:  # logged in a workout between the check above and the delete
        messages.error(request, f'{exercise.name} is in your workout history, so it can’t be deleted.')
        return redirect('exercise_list')
    messages.success(request, 'Exercise deleted.')
    return redirect('exercise_list')


# --- Templates ---------------------------------------------------------------------------------


@login_required
def template_list(request):
    templates = WorkoutTemplate.objects.visible_to(request.user).annotate(exercise_count=Count('items'))
    return render(
        request,
        'workouts/template_list.html',
        {
            'my_templates': [t for t in templates if t.owner_id],
            'example_templates': [t for t in templates if not t.owner_id],
        },
    )


@login_required
def template_create(request):
    form = TemplateForm(request.POST if request.method == 'POST' else None, user=request.user)
    if request.method == 'POST' and form.is_valid():
        template = form.save(commit=False)
        template.owner = request.user
        try:
            with transaction.atomic():  # the cap check locks the user until the template is saved
                services.check_can_create_template(request.user)
                saved = _save_named(form, template, TEMPLATE_NAME_TAKEN)
        except services.WorkoutError as error:
            messages.error(request, str(error))
            return redirect('workout_templates')
        if saved:
            messages.success(request, 'Template created. Now add its exercises.')
            return redirect('workout_template', template.pk)
    return render(request, 'workouts/template_form.html', {'form': form})


@login_required
def template_detail(request, pk):
    """An example template (read-only, with Copy and Start), or one of yours to edit."""
    template = _visible_template(request, pk)
    editable = template.owner_id == request.user.pk
    form = TemplateForm(
        request.POST if request.method == 'POST' and editable else None, instance=template, user=request.user
    )
    if request.method == 'POST':
        if not editable:
            return redirect('workout_template', template.pk)
        if form.is_valid() and _save_named(form, form.instance, TEMPLATE_NAME_TAKEN):
            messages.success(request, 'Template saved.')
            return redirect('workout_template', template.pk)
        template.refresh_from_db()  # the page heading keeps the saved name while the form shows the error
    items = list(template.items.select_related('exercise'))
    return render(
        request,
        'workouts/template_detail.html',
        {
            'template': template,
            'editable': editable,
            'form': form,
            'items': [
                {'item': item, 'form': TemplateItemForm(instance=item, prefix=f'item-{item.pk}')} for item in items
            ],
        },
    )


@login_required
def template_add_item(request, pk):
    """Pick an exercise to add to one of your templates (GET), and add it (POST)."""
    template = _own_template(request, pk)
    if request.method != 'POST':
        return render(
            request,
            'workouts/exercise_picker.html',
            {
                'template': template,
                'action': reverse('workout_template_add', args=[template.pk]),
                'back_url': reverse('workout_template', args=[template.pk]),
                'back_label': template.name,
                **_catalog_context(request),
            },
        )
    exercise_id = request.POST.get('exercise', '')
    if not exercise_id.isdigit():
        messages.error(request, 'Choose an exercise to add.')
        return redirect('workout_template', template.pk)
    exercise = _visible_exercise(request, int(exercise_id))
    try:
        services.add_template_item(template, exercise)
    except services.WorkoutError as error:
        messages.error(request, str(error))
    else:
        messages.success(request, f'{exercise.name} added.')
    return redirect('workout_template', template.pk)


@login_required
def template_generate(request):
    """Build a new template from muscles, equipment and size (ADR-023)."""
    profile = UserProfile.objects.filter(user=request.user).first()
    initial = {'equipment': ['none', *((profile.equipment or []) if profile else [])]}
    form = GenerateTemplateForm(
        request.POST if request.method == 'POST' else None, initial=initial, target_choices=services.target_choices()
    )
    if request.method == 'POST' and form.is_valid():
        data = form.cleaned_data
        try:
            generated = services.generate_template(
                request.user,
                data['name'],
                targets=data['targets'],
                equipment=data['equipment'],
                count=data['count'],
                sets=data['sets'],
                reps=data['reps'],
                cardio_minutes=data['cardio_minutes'],
            )
        except services.WorkoutError as error:
            form.add_error(None, str(error))
        else:
            template = generated.template
            notes = []
            if generated.exercises < data['count']:
                notes.append(f'Only {generated.exercises} exercises fit those choices.')
            if generated.missing:
                missing = ', '.join(services.TARGET_LABELS.get(t, t).lower() for t in generated.missing)
                notes.append(f'Nothing for {missing} with that equipment.')
            messages.success(
                request, ' '.join([f'Template “{template.name}” generated. Swap anything you don’t like.', *notes])
            )
            return redirect('workout_template', template.pk)
    return render(request, 'workouts/template_generate.html', {'form': form})


def _swap_page(request, exercise, action, back_url, back_label):
    """Alternatives that work the same muscle; a search covers the whole library instead."""
    context = {
        'current': exercise,
        'action': action,
        'back_url': back_url,
        'back_label': back_label,
    }
    if request.GET.get('q', '').strip():
        context.update(_catalog_context(request, Exercise.objects.visible_to(request.user).exclude(pk=exercise.pk)))
    else:
        context.update({'exercises': services.alternatives(request.user, exercise), 'query': ''})
    return render(request, 'workouts/exercise_swap.html', context)


def _chosen_exercise(request):
    exercise_id = request.POST.get('exercise', '')
    return _visible_exercise(request, int(exercise_id)) if exercise_id.isdigit() else None


@login_required
def template_swap_item(request, pk):
    item = _own_item(request, pk)
    back_url = f'{reverse("workout_template", args=[item.template_id])}#item-{item.pk}'
    if request.method != 'POST':
        action = reverse('workout_template_item_swap', args=[item.pk])
        return _swap_page(request, item.exercise, action, back_url, item.template.name)
    exercise = _chosen_exercise(request)
    if exercise is None:
        messages.error(request, 'Choose an exercise to swap in.')
        return redirect('workout_template_item_swap', item.pk)
    old_name = item.exercise.name
    services.swap_template_item(item, exercise)
    messages.success(request, f'Swapped {old_name} for {exercise.name}.')
    return redirect(back_url)


@login_required
def swap_entry(request, pk):
    entry = _owned_entry(request, pk)
    if request.method != 'POST':
        action = reverse('workout_swap_exercise', args=[entry.pk])
        return _swap_page(request, entry.exercise, action, _session_url(entry.session, entry), entry.session.name)
    exercise = _chosen_exercise(request)
    if exercise is None:
        messages.error(request, 'Choose an exercise to swap in.')
        return redirect('workout_swap_exercise', entry.pk)
    old_name = entry.exercise.name
    try:
        services.swap_entry(entry, exercise)
    except services.WorkoutError as error:
        messages.error(request, str(error))
    else:
        messages.success(request, f'Swapped {old_name} for {exercise.name}.')
    return _back_to_session(entry)


def _own_item(request, pk):
    return get_object_or_404(
        TemplateExercise.objects.select_related('template', 'exercise'), pk=pk, template__owner=request.user
    )


@login_required
@require_POST
def template_update_item(request, pk):
    item = _own_item(request, pk)
    form = TemplateItemForm(request.POST, instance=item, prefix=f'item-{item.pk}')
    if form.is_valid():
        form.save()
        messages.success(request, f'{item.exercise.name} updated.')
    else:
        messages.error(request, 'Sets must be 1 to 10, reps 1 to 500, and seconds 1 to 14,400 (4 hours).')
    return redirect(f'{reverse("workout_template", args=[item.template_id])}#item-{item.pk}')


@login_required
@require_POST
def template_remove_item(request, pk):
    item = _own_item(request, pk)
    item.delete()
    messages.info(request, f'{item.exercise.name} removed from the template.')
    return redirect('workout_template', item.template_id)


@login_required
@require_POST
def template_copy(request, pk):
    source = _visible_template(request, pk)
    try:
        template = services.copy_template(request.user, source)
    except services.WorkoutError as error:
        messages.error(request, str(error))
        return redirect('workout_template', source.pk)
    messages.success(request, f'Copied to “{template.name}”. Change it however you like.')
    return redirect('workout_template', template.pk)


@login_required
@require_POST
def template_delete(request, pk):
    template = _own_template(request, pk)
    if not _confirmed(request):
        return _confirm_page(
            request,
            title=f'Delete “{template.name}”?',
            message='Workouts you logged from it stay in your history.',
            action=reverse('workout_template_delete', args=[template.pk]),
            confirm_label='Delete template',
            cancel_url=reverse('workout_template', args=[template.pk]),
        )
    template.delete()
    messages.success(request, 'Template deleted.')
    return redirect('workout_templates')
