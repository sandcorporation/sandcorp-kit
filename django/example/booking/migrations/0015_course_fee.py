from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("booking", "0014_student_attachment"),
    ]

    operations = [
        migrations.AddField(
            model_name="course",
            name="fee",
            field=models.PositiveIntegerField(db_default=0, default=0, verbose_name="수강료"),
        ),
    ]
