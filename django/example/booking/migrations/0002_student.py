# 학생 모델을 더하고 예약의 학생 이름 문자열을 학생 FK 로 바꾼다(K03). 데모라 옛 행을 옮기지 않는다.

import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("booking", "0001_initial"),
        ("kit_core", "0001_initial"),
    ]

    operations = [
        migrations.CreateModel(
            name="Student",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                ("name", models.CharField(max_length=100)),
                ("phone", models.CharField(max_length=20)),
                ("access_code_hash", models.CharField(default="", max_length=128)),
                (
                    "tenant",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="kit_core.tenant",
                    ),
                ),
            ],
            options={
                "abstract": False,
                "permissions": [("read_contact", "학생 연락처 읽기")],
            },
        ),
        migrations.RemoveField(model_name="booking", name="student_name"),
        migrations.AddField(
            model_name="booking",
            name="memo",
            field=models.CharField(blank=True, default="", max_length=200),
        ),
        migrations.AddField(
            model_name="booking",
            name="student",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.PROTECT,
                related_name="bookings",
                to="booking.student",
            ),
            preserve_default=False,
        ),
    ]
