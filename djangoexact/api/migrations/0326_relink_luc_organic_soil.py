from django.db import migrations


def relink_luc_organic_soil(apps, schema_editor):
    """Editing an activity could leave OrganicSoil.land_use_change empty while the LUC still points at
    the soil, so the calculator looked up EFs for "Land Use Change" instead of the LUC's module types.
    Restore the link and drop the soil's cached results. Finalized projects are left alone."""
    OrganicSoil = apps.get_model("api", "OrganicSoil")
    lucs = apps.get_model("api", "LandUseChange").objects.filter(
        organic_soil__isnull=False, organic_soil__land_use_change__isnull=True, activity__project__is_finalized=False
    )
    for luc in lucs:
        if OrganicSoil.objects.filter(land_use_change=luc).exists():
            continue  # OneToOne: another soil already holds this LUC
        OrganicSoil.objects.filter(pk=luc.organic_soil_id).update(
            land_use_change=luc,
            last_cached_at=None,
            cached_results_total=None,
            cached_results_by_activity=None,
            cached_results_by_gas=None,
            cached_results_by_activity_by_gas=None,
            cached_units_breakdown=None,
        )


class Migration(migrations.Migration):

    dependencies = [
        ("api", "0325_invalidate_settlement_other_infrastructure_caches"),
    ]

    operations = [
        migrations.RunPython(relink_luc_organic_soil, migrations.RunPython.noop),
    ]
