"""상태 쓰기 검사기의 운영 설정 대상(`GUARDED` — 열 전부)과 신뢰된 쓰기 진입점(S006)."""

from pathlib import Path

import pytest

from tests.shared.test_check_transitions import check_transitions

MODELS = """
from django.db import models

class OpsSettings(models.Model):
    scope_key = models.CharField(max_length=26)
    values = models.JSONField(default=dict)

class OpsSettingChange(models.Model):
    name = models.CharField(max_length=100)

class Other(models.Model):
    values = models.JSONField(default=dict)
"""
OPS = 'GUARDED = {"kit_core.OpsSettings": "*", "kit_core.OpsSettingChange": "*"}\n'
HEADER = (
    "from django.contrib import admin\n"
    "from .models import OpsSettingChange, OpsSettings, Other\n"
    "from .core.ops import trusted_entry, migrate_values, ReadOnlyAdmin\n"
)


def _found(tmp_path: Path, code: str, where: str = "code.py") -> list[tuple[str, str]]:
    app = tmp_path / "app"
    (app / "core").mkdir(parents=True, exist_ok=True)
    (app / "models.py").write_text(MODELS)
    (app / "core" / "ops.py").write_text(OPS + "def f(row: OpsSettings):\n    row.save()\n")
    target = app / where
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(HEADER + code)
    return [(v.rule, v.model) for v in check_transitions.check_paths([tmp_path])]


@pytest.mark.parametrize(
    ("code", "rule", "model"),
    [
        ("OpsSettings.objects.filter(scope_key='*').update(version=2)", "S001", "OpsSettings"),
        ("OpsSettings.objects.create()", "S001", "OpsSettings"),
        ("OpsSettingChange.objects.create(name='x')", "S001", "OpsSettingChange"),
        ("def f(o):\n    OpsSettings.objects.bulk_create(o)", "S001", "OpsSettings"),
        ("def f(row: OpsSettings):\n    row.values = {}", "S002", "OpsSettings"),
        ("def f(row: OpsSettings):\n    row.save(update_fields=['values'])", "S003", "OpsSettings"),
        ("OpsSettings.objects.raw('update x')", "S004", "OpsSettings"),
        (
            "@admin.register(OpsSettings)\nclass A(admin.ModelAdmin):\n    pass",
            "S005",
            "OpsSettings",
        ),
        ("admin.site.register(OpsSettingChange)", "S005", "OpsSettingChange"),
        ("trusted_entry('cli')", "S006", "?"),
        ("def f(apps):\n    migrate_values(apps, {}, reason='', declared={})", "S006", "?"),
    ],
)
def test_ops_write_is_reported(tmp_path: Path, code: str, rule: str, model: str) -> None:
    assert (rule, model) in _found(tmp_path, code)


@pytest.mark.parametrize(
    "code",
    [
        "OpsSettings.objects.filter(scope_key='*').exists()",
        "def f(row: Other):\n    row.values = {}\n    row.save()",
        "@admin.register(OpsSettings)\nclass A(ReadOnlyAdmin):\n    pass",
    ],
)
def test_ops_read_and_other_model_pass(tmp_path: Path, code: str) -> None:
    assert _found(tmp_path, code) == []


def test_trusted_entry_in_command_and_migration_passes(tmp_path: Path) -> None:
    assert _found(tmp_path, "trusted_entry('cli')", "management/commands/kit_x.py") == []
    code = "def f(apps):\n    migrate_values(apps, {}, reason='', declared={})\n"
    assert (
        _found(tmp_path, "# transitions: migration — 운영 설정\n" + code, "migrations/m.py") == []
    )
    # migrate_values 는 관리 명령에서도 안 된다
    assert ("S006", "?") in _found(tmp_path, code, "management/commands/kit_y.py")


def test_ops_module_itself_is_allowed(tmp_path: Path) -> None:
    # `core/ops.py` 의 `row.save()` 는 허용 자리라 보고되지 않는다.
    assert _found(tmp_path, "x = 1") == []
