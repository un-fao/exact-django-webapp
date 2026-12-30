from django.db import migrations

CLEARED = dict.fromkeys(
    ("last_cached_at", "cached_results_total", "cached_results_by_activity", "cached_results_by_gas", "cached_results_by_activity_by_gas", "cached_units_breakdown")
)


def invalidate_caches(apps, schema_editor):
    """The gain-loss root-to-shoot class for stands above the AGB threshold was picked by growth rate, so it was
    always the small-stand class. Drop cached forest management results of open projects; finalized ones keep theirs."""
    ForestManagement = apps.get_model("api", "ForestManagement")
    ForestManagement.objects.filter(activity__project__is_finalized=False).update(**CLEARED)


class Migration(migrations.Migration):

    dependencies = [
        ("api", "0326_relink_luc_organic_soil"),
    ]

    operations = [
        migrations.RunPython(invalidate_caches, migrations.RunPython.noop),
    ]
