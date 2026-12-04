"""키트 마이그레이션 규칙 — 롤링 배포에서 옛 코드가 새 열을 모르고 INSERT 해도 깨지지 않게.

NOT NULL 열을 더하는 `AddField` 는 `db_default` 로 DB 기본값을 남긴다(Django 는 `default` 만이면
열을 채운 뒤 DEFAULT 를 지운다). 아래 목록은 이 규칙 전에 나간 마이그레이션 — 늘리지 않는다.
"""

from __future__ import annotations

from django.db.migrations.loader import MigrationLoader
from django.db.migrations.operations import AddField
from django.db.models import NOT_PROVIDED

RELEASED = {
    ("kit_ai", "0004_rulerun_depth", "rulerun", "depth"),
    ("kit_ai", "0005_airun_error_code", "airun", "error_code"),
    ("kit_notify", "0002_alimtalk_sms", "template", "buttons"),
    ("kit_notify", "0002_alimtalk_sms", "template", "fallback_template"),
    ("kit_notify", "0002_alimtalk_sms", "template", "kakao_status"),
    ("kit_notify", "0002_alimtalk_sms", "template", "kakao_template_code"),
}


def test_added_not_null_columns_keep_a_database_default() -> None:
    loader = MigrationLoader(None, ignore_no_migrations=True)
    missing = set()
    for (app, name), migration in loader.disk_migrations.items():
        if not app.startswith("kit_"):
            continue
        for op in migration.operations:
            if not isinstance(op, AddField):
                continue
            field = op.field
            if field.null or field.default is NOT_PROVIDED:
                continue
            if field.db_default is NOT_PROVIDED:
                missing.add((app, name, op.model_name, op.name))
    assert missing - RELEASED == set()
