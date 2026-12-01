from django.db import migrations, models


class Migration(migrations.Migration):
    """웹훅 조회 범위 (tenant, adapter, account_id, provider_id) 유일 — 채우기(0005) 뒤 따로."""

    dependencies = [
        ("kit_notify", "0005_recorded_account"),
    ]

    operations = [
        migrations.AddConstraint(
            model_name="message",
            constraint=models.UniqueConstraint(
                condition=models.Q(
                    models.Q(("provider_id", ""), _negated=True),
                    models.Q(("account_id", ""), _negated=True),
                ),
                fields=("tenant", "adapter", "account_id", "provider_id"),
                name="kit_notify_message_provider_id",
            ),
        ),
    ]
