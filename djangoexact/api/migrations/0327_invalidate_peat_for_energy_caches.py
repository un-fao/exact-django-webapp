from django.db import migrations
from django.db.models import Q

CLEARED = dict.fromkeys(
    ("last_cached_at", "cached_results_total", "cached_results_by_activity", "cached_results_by_gas", "cached_results_by_activity_by_gas", "cached_units_breakdown")
)


def invalidate_caches(apps, schema_editor):
    """Peat used for energy now books no off-site CO2, so cached results of open organic soil modules that set the
    flag are stale. Finalized projects are left alone: their results must not move."""
    OrganicSoil = apps.get_model("api", "OrganicSoil")
    OrganicSoil.objects.filter(activity__project__is_finalized=False).filter(
        Q(is_peat_for_energy_start=True) | Q(is_peat_for_energy_w=True) | Q(is_peat_for_energy_wo=True)
    ).update(**CLEARED)


class Migration(migrations.Migration):

    dependencies = [
        ("api", "0326_relink_luc_organic_soil"),
    ]

    operations = [
        migrations.RunPython(invalidate_caches, migrations.RunPython.noop),
    ]
