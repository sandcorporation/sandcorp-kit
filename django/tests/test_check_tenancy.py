"""`tools/check_tenancy.py` — 금지 길을 잡고, 키트·데모 코드에는 위반이 없다."""

import ast
import importlib.util
import sys
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).resolve().parents[2]


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("check_tenancy", ROOT / "tools/check_tenancy.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclass 가 모듈을 찾는다
    spec.loader.exec_module(module)
    return module


check_tenancy = _load()

MODELS = """
from django.db import models
class Booking(TenantScoped):
    course = models.ForeignKey(Course, on_delete=models.PROTECT)
    status = models.CharField(max_length=16)
"""


def _rules(tmp_path: Path, code: str) -> list[str]:
    (tmp_path / "models.py").write_text(MODELS)
    (tmp_path / "code.py").write_text(code)
    return [v.rule for v in check_tenancy.check_paths([tmp_path])]


@pytest.mark.parametrize(
    ("code", "rule"),
    [
        ("Booking.objects.filter(pk=1).update(course=c)", "T003"),
        ("Booking.objects.filter(pk=1).update(course_id=2)", "T003"),
        ("Booking.objects.update(tenant=t)", "T003"),
        ("Booking.objects.update(**values)", "T003"),
        ("Booking.objects.bulk_update(objs, ['course'])", "T003"),
        ("Booking.objects.bulk_create(objs)", "T003"),
        ("Booking.objects.raw('select 1')", "T001"),
        ("Booking.objects.extra(where=['1=1'])", "T001"),
        ("Booking.objects.annotate(x=RawSQL('1', []))", "T001"),
        ("Booking.objects.annotate(x=expressions.RawSQL('1', []))", "T001"),
        ("Booking._base_manager.all()", "T002"),
        ("Booking.objects.get(pk=1)", "T004"),
        ("Booking.objects.filter(status='x').get(id=1)", "T004"),
        ("get_object_or_404(Booking, pk=1)", "T004"),
        # #62 리뷰어 재현(test_checker_misses) — 모두 놓쳤다
        ("Booking._meta.base_manager.all()", "T002"),
        ("connection.cursor().execute('select 1')", "T001"),
        ("from django.db.models.expressions import RawSQL as R", "T001"),
        # #62 2차 리뷰 — 문자열 getattr·Func template·query 내부·DB-API 연결
        ("getattr(Booking, '_base_manager').all()", "T002"),
        ("getattr(Booking._meta, 'base_manager').all()", "T002"),
        ("getattr(expressions, 'RawSQL')('1', [])", "T001"),
        ("getattr(Booking.objects, 'raw')('select 1')", "T001"),
        ("attrgetter('_base_manager')(Booking)", "T002"),
        ("Booking.objects.annotate(x=Func(template='(select 1)'))", "T001"),
        ("Booking.objects.annotate(x=Aggregate(F('id'), template='(select 1)'))", "T001"),
        ("class Sneak(Func):\n    template = '(select 1)'", "T001"),
        ("class Base(Func):\n    pass\nclass Sneak(Base):\n    template = '(select 1)'", "T001"),
        ("qs.query.add_extra(None, None, ['1=1'], None, None, None)", "T001"),
        ("connection.connection.execute('select 1')", "T001"),
        ("connections['default'].connection.execute('select 1')", "T001"),
    ],
)
def test_forbidden_path_is_reported(tmp_path: Path, code: str, rule: str) -> None:
    assert _rules(tmp_path, code) == [rule]


@pytest.mark.parametrize(
    "code",
    [
        "Booking.objects.filter(course__name='x').update(status='done')",
        "scoped_update(Booking.objects.filter(pk=1), course=c)",
        "get_scoped(Booking, 1)",
        "Booking.objects.get(student_name='x')",
        "Booking._base_manager.all()  # check_tenancy: allow — 시험",
        "Booking.objects.annotate(x=Func(F('name'), function='LOWER'))",
        "class Lower(Func):\n    function = 'LOWER'",
        "getattr(Booking, 'objects').filter(status='x')",
        "connection.vendor",
    ],
)
def test_allowed_path_is_not_reported(tmp_path: Path, code: str) -> None:
    assert _rules(tmp_path, code) == []


@pytest.mark.parametrize("mark", ["# check_tenancy: allow", "# check_tenancy: allow —"])
def test_allow_without_reason_is_reported(tmp_path: Path, mark: str) -> None:
    assert _rules(tmp_path, f"Booking._base_manager.all()  {mark}") == ["T000", "T002"]


def test_tests_folder_is_skipped(tmp_path: Path) -> None:
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "x.py").write_text("Booking._base_manager.all()")
    assert check_tenancy.check_paths([tmp_path]) == []


def test_kit_and_demo_code_have_no_violations(
    kit_and_demo_parsed: dict[Path, tuple[str, ast.Module]],
) -> None:
    assert check_tenancy.check_parsed(kit_and_demo_parsed) == []


def test_main_exit_code(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (tmp_path / "bad.py").write_text("Booking.objects.raw('x')\n")
    assert check_tenancy.main([str(tmp_path)]) == 1
    assert "T001" in capsys.readouterr().out
    assert check_tenancy.main([]) == 2
