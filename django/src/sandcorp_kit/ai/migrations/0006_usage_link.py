"""AiRun 을 사용량 모듈(M17)에 잇는다 — 비용(USD)·예약 연결. 옛 원화 칸·`AiBudget` 은 이전(U06) 때까지 둔다."""

from decimal import Decimal

import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("kit_ai", "0005_airun_error_code"),
        ("kit_usage", "0001_initial"),
    ]

    operations = [
        migrations.AddField(
            model_name="airun",
            name="cost_usd",
            field=models.DecimalField(
                db_default=Decimal("0"), decimal_places=6, default=Decimal("0"), max_digits=14
            ),
        ),
        migrations.AddField(
            model_name="airun",
            name="usage_reservation",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="+",
                to="kit_usage.usagereservation",
            ),
        ),
        migrations.AlterField(
            model_name="airun",
            name="error_code",
            field=models.CharField(blank=True, default="", max_length=120),
        ),
    ]
