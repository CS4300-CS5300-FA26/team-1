from django.urls import path

from . import views

urlpatterns = [
    path('', views.hub, name='workouts'),
    path('history/', views.history, name='workout_history'),
    path('start/', views.start, name='workout_start'),
    path('start/today/', views.start_today, name='workout_start_today'),
    path('sessions/<int:pk>/', views.session_detail, name='workout_session'),
    path('sessions/<int:pk>/details/', views.update_details, name='workout_details'),
    path('sessions/<int:pk>/add/', views.add_exercise, name='workout_add_exercise'),
    path('sessions/<int:pk>/finish/', views.finish, name='workout_finish'),
    path('sessions/<int:pk>/cancel/', views.cancel, name='workout_cancel'),
    path('sessions/<int:pk>/delete/', views.delete, name='workout_delete'),
    path('sessions/<int:pk>/save-template/', views.save_as_template, name='workout_save_template'),
    path('entries/<int:pk>/remove/', views.remove_entry, name='workout_remove_entry'),
    path('entries/<int:pk>/rest/', views.update_rest, name='workout_update_rest'),
    path('entries/<int:pk>/sets/', views.add_set, name='workout_add_set'),
    path('sets/<int:pk>/', views.update_set, name='workout_update_set'),
    path('sets/<int:pk>/delete/', views.delete_set, name='workout_delete_set'),
    path('exercises/', views.exercise_list, name='exercise_list'),
    path('exercises/new/', views.exercise_create, name='exercise_create'),
    path('exercises/<int:pk>/edit/', views.exercise_edit, name='exercise_edit'),
    path('exercises/<int:pk>/delete/', views.exercise_delete, name='exercise_delete'),
    path('templates/', views.template_list, name='workout_templates'),
    path('templates/new/', views.template_create, name='workout_template_create'),
    path('templates/<int:pk>/', views.template_detail, name='workout_template'),
    path('templates/<int:pk>/add/', views.template_add_item, name='workout_template_add'),
    path('templates/<int:pk>/copy/', views.template_copy, name='workout_template_copy'),
    path('templates/<int:pk>/delete/', views.template_delete, name='workout_template_delete'),
    path('templates/items/<int:pk>/', views.template_update_item, name='workout_template_item'),
    path('templates/items/<int:pk>/remove/', views.template_remove_item, name='workout_template_item_remove'),
]
