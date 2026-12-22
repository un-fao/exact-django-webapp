from django.db import migrations
from django.db.models import Q


def invalidate_forest_logging_caches(apps, schema_editor):
    """Logging and disturbances skipped their last recurrence in the horizon (20 years every 8 cut in 0 and 8, not 16),
    so cached results of non-finalized forest modules with either are stale. Finalized projects are left alone."""
    ForestManagement = apps.get_model("api", "ForestManagement")
    has_logging = Q(logging_recurrence_yrs_start__gt=0) | Q(logging_recurrence_yrs_w__gt=0) | Q(logging_recurrence_yrs_wo__gt=0)
    ForestManagement.objects.filter(has_logging | Q(disturbances__isnull=False), activity__project__is_finalized=False).update(
        last_cached_at=None,
        cached_results_total=None,
        cached_results_by_activity=None,
        cached_results_by_gas=None,
        cached_results_by_activity_by_gas=None,
        cached_units_breakdown=None,
    )


class Migration(migrations.Migration):

    dependencies = [
        ("api", "0327_fire_type_spanish_names"),
    ]

    operations = [
        migrations.RunPython(invalidate_forest_logging_caches, migrations.RunPython.noop),
    ]
