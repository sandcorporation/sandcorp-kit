# 봉인 열이 복호 실패를 견딘다(`on_failure="unreadable"`) — 열 모양은 그대로, 동작만 켠다.

from django.db import migrations

import sandcorp_kit.core.encfields


class Migration(migrations.Migration):
    dependencies = [
        ("kit_inquiry", "0001_initial"),
    ]

    operations = [
        migrations.AlterField(
            model_name="inquiry",
            name=name,
            field=sandcorp_kit.core.encfields.EncryptedField(
                blank=True, default="", on_failure="unreadable"
            ),
        )
        for name in ("name", "email", "phone", "body")
    ]
