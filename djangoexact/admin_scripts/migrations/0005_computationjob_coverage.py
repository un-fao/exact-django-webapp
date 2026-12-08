from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('admin_scripts', '0004_module_test_run_and_max_rows'),
    ]

    operations = [
        migrations.AddField(
            model_name='computationjob',
            name='coverage',
            field=models.JSONField(blank=True, default=dict),
        ),
    ]
