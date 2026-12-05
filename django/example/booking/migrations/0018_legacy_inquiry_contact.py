from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("booking", "0017_legacy_inquiry"),
    ]

    operations = [
        migrations.AddField(
            model_name="legacyinquiry",
            name="contact",
            field=models.CharField(blank=True, default="", max_length=200),
        ),
    ]
