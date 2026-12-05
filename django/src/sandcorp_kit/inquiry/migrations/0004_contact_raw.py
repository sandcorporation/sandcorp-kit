# 연락처 원문 봉인 칸(Inquiry.contact) — 이메일·전화로 나뉘지 않는 자유 글 연락처(0.9.1).
# 배포된 판이라 0001 에 합치지 않는다. 빈 값은 봉인하지 않으므로 옛 행은 그대로 빈 칸이고,
# 옛 코드가 이 열을 모르고 INSERT 해도 깨지지 않게 DB 기본값(`db_default`)을 남긴다.

from django.db import migrations

import sandcorp_kit.core.encfields


class Migration(migrations.Migration):
    dependencies = [
        ("kit_inquiry", "0003_submit_attempt"),
    ]

    operations = [
        migrations.AddField(
            model_name="inquiry",
            name="contact",
            field=sandcorp_kit.core.encfields.EncryptedField(
                blank=True, db_default="", default="", on_failure="unreadable"
            ),
        ),
    ]
