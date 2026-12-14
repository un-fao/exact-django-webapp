"""Spanish names of the peat wildfire types: a wildfire on peat is not a forest fire."""

from django.db import migrations

NAMES_ES = {
    "Wildfire Undrained Peat": ("Incendio forestal en Turba sin drenar", "Incendio no controlado en turba no drenada"),
    "Wildfire Drained Peat": ("Incendio forestal en Turba Drenada", "Incendio no controlado en turba drenada"),
}


def rename(apps, schema_editor, new=True):
    FireType = apps.get_model("api", "FireType")
    for name_en, (old_es, new_es) in NAMES_ES.items():
        FireType.objects.filter(name_en=name_en).update(name_es=new_es if new else old_es)


def restore(apps, schema_editor):
    rename(apps, schema_editor, new=False)


class Migration(migrations.Migration):

    dependencies = [
        ("api", "0326_relink_luc_organic_soil"),
    ]

    operations = [
        migrations.RunPython(rename, restore),
    ]
