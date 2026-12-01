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
                models.F("tenant"),
                models.F("adapter"),
                models.F("account_id"),
                models.Case(
                    models.When(
                        models.Q(("provider_id", ""), ("account_id", ""), _connector="OR"),
                        then=models.Value(None),
                    ),
                    default=models.F("provider_id"),
                    output_field=models.CharField(max_length=200),
                ),
                name="kit_notify_message_provider_id",
            ),
        ),
    ]
