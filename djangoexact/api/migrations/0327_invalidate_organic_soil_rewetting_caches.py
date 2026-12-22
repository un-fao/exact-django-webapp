from django.db import migrations

CLEARED = dict.fromkeys(
    ("last_cached_at", "cached_results_total", "cached_results_by_activity", "cached_results_by_gas", "cached_results_by_activity_by_gas", "cached_units_breakdown")
)


def invalidate_caches(apps, schema_editor):
    """Rewetting now reads the entered "Area not drained or rewetted" instead of deriving it from the drained area,
    so cached results of open organic soil modules with a drained start are stale. Finalized projects are left alone."""
    OrganicSoil = apps.get_model("api", "OrganicSoil")
    OrganicSoil.objects.filter(activity__project__is_finalized=False, drainage_area_start__gt=0).update(**CLEARED)


class Migration(migrations.Migration):

    dependencies = [
        ("api", "0326_relink_luc_organic_soil"),
    ]

    operations = [
        migrations.RunPython(invalidate_caches, migrations.RunPython.noop),
    ]
