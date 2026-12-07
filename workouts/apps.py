from django.apps import AppConfig
from django.db import DEFAULT_DB_ALIAS, connections
from django.db.models.signals import post_migrate


def sync_catalog_after_migrate(sender, using=DEFAULT_DB_ALIAS, verbosity=1, **kwargs):
    """Keep the built-in exercises and example templates in step with the catalog file after every migrate.

    The same pattern as the recipe catalog (nutrition/apps.py). Skipped when the tables don't exist (for example
    after `migrate workouts zero`).
    """
    from .catalog import sync_catalog
    from .models import Exercise

    if using != DEFAULT_DB_ALIAS:
        return
    if Exercise._meta.db_table not in connections[using].introspection.table_names():
        return
    result = sync_catalog()
    if verbosity >= 2:
        print(  # noqa: T201
            f'Synced workout catalog: {result.exercises} exercises ({result.deactivated} retired), '
            f'{result.templates} example templates.'
        )


class WorkoutsConfig(AppConfig):
    name = 'workouts'

    def ready(self):
        post_migrate.connect(sync_catalog_after_migrate, sender=self)
