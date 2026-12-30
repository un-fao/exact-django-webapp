from django.db import migrations
from django.db.models import Q

CLEARED = dict.fromkeys(
    ("last_cached_at", "cached_results_total", "cached_results_by_activity", "cached_results_by_gas", "cached_results_by_activity_by_gas", "cached_units_breakdown")
)
PEAT_WILDFIRES = ("Wildfire Drained Peat", "Wildfire Undrained Peat")


def invalidate_caches(apps, schema_editor):
    """Peat wildfires burned the whole activity area; they now burn only the drained or undrained part, so cached
    results of open organic soil modules using one are stale. Finalized projects are left alone."""
    OrganicSoil = apps.get_model("api", "OrganicSoil")
    OrganicSoil.objects.filter(activity__project__is_finalized=False).filter(
        Q(fire_type_w__name_en__in=PEAT_WILDFIRES) | Q(fire_type_wo__name_en__in=PEAT_WILDFIRES)
    ).update(**CLEARED)


class Migration(migrations.Migration):

    dependencies = [
        ("api", "0326_relink_luc_organic_soil"),
    ]

    operations = [
        migrations.RunPython(invalidate_caches, migrations.RunPython.noop),
    ]
