# Additive only: two nullable columns on HardCase. Existing rows keep NULL and
# are skipped by the object-changed check.

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("annotation", "0026_remove_qualityscore_reference_submission_and_more"),
    ]

    operations = [
        migrations.AddField(
            model_name="hardcase",
            name="label_voxel_count",
            field=models.PositiveBigIntegerField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="hardcase",
            name="label_bbox",
            field=models.JSONField(blank=True, null=True),
        ),
    ]
