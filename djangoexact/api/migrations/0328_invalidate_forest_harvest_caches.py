from django.db import migrations
from django.db.models import Q

CLEARED = {
    "last_cached_at": None,
    "cached_results_total": None,
    "cached_results_by_activity": None,
    "cached_results_by_gas": None,
    "cached_results_by_activity_by_gas": None,
    "cached_units_breakdown": None,
}


def invalidate_caches(apps, schema_editor):
    """Logging and disturbances skipped their last event when the recurrence did not divide the years left in the
    horizon, and a rotation start year cut trailing harvests. Forest modules with any of them, and the harvested wood
    pools they feed, are stale. Finalized projects keep their results."""
    ForestManagement = apps.get_model("api", "ForestManagement")
    HarvestedWoodProducts = apps.get_model("api", "HarvestedWoodProducts")
    harvests = Q(disturbances__isnull=False) | Q(logging_recurrence_yrs_start__gt=0) | Q(logging_recurrence_yrs_w__gt=0) | Q(logging_recurrence_yrs_wo__gt=0)
    harvests |= Q(rotation_length_yrs_start__gt=0) | Q(rotation_length_yrs_w__gt=0) | Q(rotation_length_yrs_wo__gt=0)
    stale = ForestManagement.objects.filter(harvests, activity__project__is_finalized=False).values("pk")
    ForestManagement.objects.filter(pk__in=stale).update(**CLEARED)
    HarvestedWoodProducts.objects.filter(activity__project__is_finalized=False).update(**CLEARED)


class Migration(migrations.Migration):

    dependencies = [
        ("api", "0327_fire_type_spanish_names"),
    ]

    operations = [
        migrations.RunPython(invalidate_caches, migrations.RunPython.noop),
    ]
