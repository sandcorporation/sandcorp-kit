from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("kit_auth", "0006_exact_identifiers"),
    ]

    operations = [
        migrations.AddField(
            model_name="externalidentity",
            name="issuer",
            field=models.CharField(blank=True, db_default="", default="", max_length=512),
        ),
    ]
