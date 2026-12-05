from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("booking", "0016_student_retention"),
    ]

    operations = [
        migrations.CreateModel(
            name="LegacyInquiry",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                ("name", models.CharField(max_length=100)),
                ("email", models.CharField(blank=True, default="", max_length=254)),
                ("phone", models.CharField(blank=True, default="", max_length=30)),
                ("category", models.CharField(max_length=30)),
                ("message", models.TextField()),
                ("created_at", models.DateTimeField()),
                ("handled_at", models.DateTimeField(blank=True, null=True)),
            ],
        ),
    ]
