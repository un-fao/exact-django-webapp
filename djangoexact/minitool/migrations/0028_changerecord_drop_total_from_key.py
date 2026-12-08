"""Take ``total`` out of ChangeRecord.csv_row_data, which is part of the unique key.

With the computed total inside the key, every recompute of the same input
inserted a new row, so stale totals piled up and were pooled into the scenario
statistics. Keep the newest row per input, then strip the key.
"""
from django.db import migrations

DEDUPE = """
DELETE FROM minitool_changerecord WHERE id IN (
    SELECT id FROM (
        SELECT id, row_number() OVER (
            PARTITION BY module_type, region, climate, moisture, soil_type,
                         field, from_value, to_value, custom_filters,
                         csv_row_data - 'total'
            ORDER BY id DESC
        ) AS rn
        FROM minitool_changerecord
    ) ranked WHERE rn > 1
)
"""
STRIP = "UPDATE minitool_changerecord SET csv_row_data = csv_row_data - 'total' WHERE csv_row_data ? 'total'"


def forwards(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return  # jsonb operators; the app only runs on Postgres
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(DEDUPE)
        cursor.execute(STRIP)


class Migration(migrations.Migration):
    dependencies = [("minitool", "0027_remove_emissionscenario_results")]

    operations = [migrations.RunPython(forwards, migrations.RunPython.noop)]
