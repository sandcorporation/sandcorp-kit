"""`tools/check_transitions.py` — 상태 쓰기 기본 거부(M0.2 ②, core.md 「상태 쓰기 검사」)."""

import ast
import importlib.util
import sys
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).resolve().parents[3]


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "check_transitions", ROOT / "tools/check_transitions.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclass 가 모듈을 찾는다
    spec.loader.exec_module(module)
    return module


check_transitions = _load()

MODELS = """
from django.db import models
from sandcorp_kit.core.models import TenantScoped

class Outbox(models.Model):
    status = models.CharField(max_length=16)
    locked_until = models.DateTimeField(null=True)
    attempts = models.IntegerField(default=0)

class Ticket(TenantScoped):
    status = models.CharField(max_length=16)
    note = models.CharField(max_length=16)

class Message(TenantScoped):
    status = models.CharField(max_length=16)

class AiBudget(TenantScoped):
    reserved = models.IntegerField(default=0)
"""

# 아직 옮기지 않은 대상(Outbox)과 전이표로 옮긴 대상(Ticket, initial pending).
TRANSITIONS = 'UNMOVED = {"kit_app.Outbox": "status"}\n'
MACHINES = """
from .models import Ticket
TICKET = StateMachine(Ticket, kinds={}, initial={"pending"}, edges={})
"""
HEADER = (
    "from django.contrib import admin\n"
    "from django.db import connection\n"
    "from .models import AiBudget, Message, Outbox, Ticket\n"
)


def _tree(tmp_path: Path) -> Path:
    app = tmp_path / "app"
    (app / "core").mkdir(parents=True)
    (app / "models.py").write_text(MODELS)
    (app / "machines.py").write_text(MACHINES)
    (app / "core" / "transitions.py").write_text(TRANSITIONS)
    return app


def _found(tmp_path: Path, code: str) -> list[tuple[str, str]]:
    app = _tree(tmp_path)
    (app / "code.py").write_text(HEADER + code)
    return [(v.rule, v.model) for v in check_transitions.check_paths([tmp_path])]


@pytest.mark.parametrize(
    ("code", "rule", "model"),
    [
        # 리터럴·동적 키워드
        ("Outbox.objects.filter(pk=1).update(status='done')", "S001", "Outbox"),
        ("def f(c):\n    Outbox.objects.filter(pk=1).update(**c)", "S001", "Outbox"),
        ("def f(f, v):\n    Outbox.objects.filter(pk=1).update(**{f: v})", "S001", "Outbox"),
        ("def f(qs, c):\n    scoped_update(qs, **c)", "S001", "?"),
        ("Outbox.objects.all()._update({})", "S001", "Outbox"),
        ("Ticket.objects.update(status='done')", "S001", "Ticket"),
        # 속성 쓰기 + 저장
        ("def f(row: Outbox):\n    row.status = 'done'", "S002", "Outbox"),
        ("def f(row: Outbox, name):\n    setattr(row, name, 1)", "S002", "Outbox"),
        ("def f(row: Outbox):\n    setattr(row, 'status', 1)", "S002", "Outbox"),
        ("def f(row: Outbox):\n    row.save()", "S003", "Outbox"),
        ("def f(row: Outbox):\n    row.save(update_fields=['status'])", "S003", "Outbox"),
        ("def f(row, fields):\n    row.save(update_fields=fields)", "S003", "?"),
        ("def f():\n    row = Outbox(key=1)\n    row.save(force_insert=True)", "S003", "Outbox"),
        # 대량
        ("def f(o):\n    Outbox.objects.bulk_update(o, ['status'])", "S001", "Outbox"),
        ("def f(o, fields):\n    Outbox.objects.bulk_update(o, fields)", "S001", "Outbox"),
        ("def f(o):\n    Outbox.objects.bulk_create(o)", "S001", "Outbox"),
        ("def f(o):\n    scoped_bulk_create(Ticket, o)", "S001", "Ticket"),
        ("def f(o):\n    scoped_bulk_update(Ticket, o, ['status'])", "S001", "Ticket"),
        ("Outbox.objects.create(status='sending')", "S001", "Outbox"),
        ("Ticket.objects.create(status='done')", "S001", "Ticket"),
        ("def f(c):\n    Ticket.objects.create(**c)", "S001", "Ticket"),
        ("Outbox.objects.get_or_create(key=1, defaults={'status': 'x'})", "S001", "Outbox"),
        ("def f(d):\n    Outbox.objects.update_or_create(key=1, defaults=d)", "S001", "Outbox"),
        ("Outbox.objects.get_or_create(key=1, status='x')", "S001", "Outbox"),
        # 우회
        ("Outbox.objects.raw('update x')", "S004", "Outbox"),
        ("Outbox.objects.extra(where=['1=1'])", "S004", "Outbox"),
        ("connection.cursor().execute('update x')", "S004", "?"),
        ("x = RawSQL('1', [])", "S004", "?"),
        # 관리 화면
        ("@admin.register(Outbox)\nclass A(admin.ModelAdmin):\n    pass", "S005", "Outbox"),
        ("admin.site.register(Ticket)", "S005", "Ticket"),
        (
            "class A(admin.ModelAdmin):\n    readonly_fields = ('note',)\n"
            "admin.site.register(Ticket, A)",
            "S005",
            "Ticket",
        ),
        # 별칭
        (
            "def f():\n    qs = Outbox.objects.filter(pk=1)\n    qs.update(status='x')",
            "S001",
            "Outbox",
        ),
        (
            "def f():\n    qs = Outbox.objects.filter(pk=1)\n    qs = qs.exclude(pk=2)\n"
            "    qs.update(status='x')",
            "S001",
            "Outbox",
        ),
        (
            "def f():\n    for row in Outbox.objects.all():\n        row.status = 'x'",
            "S002",
            "Outbox",
        ),
        (
            "def f():\n    row, _ = Outbox.objects.get_or_create(key=1)\n    row.save()",
            "S003",
            "Outbox",
        ),
        (
            "def _rows() -> 'QuerySet[Outbox]':\n    return Outbox.objects.all()\n"
            "def f():\n    _rows().update(status='x')",
            "S001",
            "Outbox",
        ),
        (
            "def _one() -> Outbox:\n    return Outbox.objects.get(pk=1)\n"
            "def f():\n    _one().status = 'x'",
            "S002",
            "Outbox",
        ),
        # 인자 receiver(주석 없음)·getattr receiver — 해석 불가 + 보호 열
        ("def f(row):\n    row.status = 'x'", "S002", "?"),
        ("def f(row):\n    row.save()", "S003", "?"),
        ("def f(qs):\n    qs.update(status='x')", "S001", "?"),
        ("def f(h):\n    getattr(h, 'row').status = 'x'", "S002", "?"),
        ("def f(h):\n    getattr(h, 'row').save()", "S003", "?"),
        # 분기마다 출처가 다르면 해석 불가
        (
            "def f(flag):\n    if flag:\n        x = Message.objects.get(pk=1)\n"
            "    else:\n        x = Outbox.objects.get(pk=1)\n    x.status = 'x'",
            "S002",
            "?",
        ),
    ],
)
def test_state_write_is_reported(tmp_path: Path, code: str, rule: str, model: str) -> None:
    assert (rule, model) in _found(tmp_path, code)


@pytest.mark.parametrize(
    "code",
    [
        # 임대 열·그 밖의 칸
        "Outbox.objects.filter(pk=1).update(locked_until=None, attempts=F('attempts') + 1)",
        (
            "def f(row: Outbox):\n    row.locked_until = None\n"
            "    row.save(update_fields=['locked_until'])"
        ),
        "def f(o):\n    Outbox.objects.bulk_update(o, ['attempts'])",
        "Outbox.objects.update_or_create(key=1, defaults={'attempts': 0})",
        # initial 안 생성·상태 없는 생성
        "Ticket.objects.create(status='pending')",
        "Ticket.objects.create(note='x')",
        "Outbox.objects.create(key=1)",
        # 새 행 — 같은 함수가 첫 상태를 검사
        (
            "def f():\n    row = Ticket(note='x')\n    TICKET.check_initial(row.status)\n"
            "    row.save(force_insert=True)"
        ),
        # 다른 모델 — 같은 앱 비대상(Message·AiBudget)
        "Message.objects.filter(pk=1).update(status='sent')",
        "def f(c):\n    Message.objects.filter(pk=1).update(**c)",
        "def f(m: Message):\n    m.status = 'x'\n    m.save()",
        "def f():\n    m = Message(status='x')\n    m.save()",
        "def f(row):\n    b = AiBudget.objects.get(pk=1)\n    b.reserved = 1\n    b.save()",
        (
            "def _message(row) -> Message:\n    return row\n"
            "def f(row):\n    m = _message(row)\n    m.save()"
        ),
        "def f(objs):\n    Message.objects.bulk_create(objs)",
        # 해석 불가지만 보호 열이 리터럴로 안 보임
        "def f(qs):\n    qs.update(reserved=1)",
        "def f(o):\n    o.reserved = 1\n    o.save(update_fields=['reserved'])",
        # 모델 아닌 객체
        "def f(record: Record):\n    setattr(record, 'status', 1)",
        "def f(book):\n    book.save(buffer)",
        "class Row:\n    def mark(self):\n        self.status = 'x'",
        "def f(d):\n    d.update({'status': 1})",
        # 읽기 전용 관리 화면
        (
            "class A(admin.ModelAdmin):\n    readonly_fields = ('status',)\n"
            "admin.site.register(Ticket, A)"
        ),
        "admin.site.register(Message)",
        # 표지
        "def f(row):\n    row.save()  # transitions: not-target Message — 알림 행",
        (
            "def f(row):\n    row.save(\n        force_update=True,\n"
            "    )  # transitions: not-target Message — 알림 행"
        ),
    ],
)
def test_allowed_write_is_not_reported(tmp_path: Path, code: str) -> None:
    assert _found(tmp_path, code) == []


@pytest.mark.parametrize(
    "mark",
    [
        "# transitions: not-target Outbox — 대상이다",
        "# transitions: not-target Nope — 모르는 모델",
        "# transitions: not-target Message",
        "# transitions: migration — 마이그레이션 밖",
        "# transitions: whatever — 모르는 표지",
    ],
)
def test_bad_mark_is_reported(tmp_path: Path, mark: str) -> None:
    assert ("S000", "?") in _found(tmp_path, f"def f(row):\n    row.save()  {mark}")


def test_non_target_model_method_passes(tmp_path: Path) -> None:
    app = _tree(tmp_path)
    (app / "models.py").write_text(  # AiBudget 의 메서드 — self 는 대상 밖 모델
        MODELS + "\n    def mark(self):\n        self.status = 'x'\n        super().save()\n"
    )
    assert check_transitions.check_paths([tmp_path]) == []


def test_target_model_method_is_reported(tmp_path: Path) -> None:
    app = _tree(tmp_path)
    (app / "models.py").write_text(
        MODELS.replace(
            "    attempts = models.IntegerField(default=0)\n",
            "    attempts = models.IntegerField(default=0)\n\n"
            "    def mark(self):\n        self.status = 'x'\n        super().save()\n",
        )
    )
    found = {(v.rule, v.model, v.scope) for v in check_transitions.check_paths([tmp_path])}
    assert found == {("S002", "Outbox", "Outbox.mark"), ("S003", "Outbox", "Outbox.mark")}


def test_scope_is_target_app_and_importers(tmp_path: Path) -> None:
    _tree(tmp_path)
    other = tmp_path / "other"
    other.mkdir()
    (other / "free.py").write_text("def f(row):\n    row.status = 'x'\n")
    (other / "user.py").write_text(
        "from app.models import Outbox as O\ndef f():\n    O.objects.update(status='x')\n"
    )
    found = [
        (Path(v.path).name, v.rule, v.model) for v in check_transitions.check_paths([tmp_path])
    ]
    assert found == [("user.py", "S001", "Outbox")]


def test_allowed_places(tmp_path: Path) -> None:
    app = _tree(tmp_path)
    write = "def f(row: Outbox):\n    row.status = 'x'\n    row.save()\n"
    (app / "core" / "transitions.py").write_text(
        TRANSITIONS + "from app.models import Outbox\n" + write
    )
    (app / "tests").mkdir()
    (app / "tests" / "x.py").write_text(HEADER + write)
    (app / "test_y.py").write_text(HEADER + write)
    assert check_transitions.check_paths([tmp_path]) == []


def test_data_migration_needs_mark(tmp_path: Path) -> None:
    app = _tree(tmp_path)
    (app / "migrations").mkdir()
    code = (
        "def forward(apps, schema_editor):\n"
        "    Outbox = apps.get_model('kit_app', 'Outbox')\n"
        "    Outbox.objects.update(status='done')\n"
    )
    (app / "migrations" / "0002_x.py").write_text(code)
    assert [(v.rule, v.model) for v in check_transitions.check_paths([tmp_path])] == [
        ("S001", "Outbox")
    ]
    (app / "migrations" / "0002_x.py").write_text(
        "# transitions: migration — 옛 상태 이름을 옮긴다\n" + code
    )
    assert check_transitions.check_paths([tmp_path]) == []


def test_moves_list(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    app = _tree(tmp_path)
    (app / "code.py").write_text(HEADER + "def f(row: Outbox):\n    row.save()\n")
    moves = tmp_path / "moves.txt"
    paths = [str(tmp_path)]
    assert check_transitions.main(["--moves", str(moves), *paths]) == 1
    assert "S003" in capsys.readouterr().out

    assert check_transitions.main(["--list", *paths]) == 0
    listed = capsys.readouterr().out
    assert listed.strip().endswith("code.py f S003 Outbox")
    moves.write_text("# 옮길 자리\n" + listed)
    assert check_transitions.main(["--moves", str(moves), *paths]) == 0

    # 옮긴 뒤에도 목록에 남은 줄은 실패
    (app / "code.py").write_text(HEADER)
    assert check_transitions.main(["--moves", str(moves), *paths]) == 1
    assert "목록에서 지운다" in capsys.readouterr().out
    assert check_transitions.main([]) == 2


def test_repo_state_writes_match_moves_list(
    capsys: pytest.CaptureFixture[str],
    transitions_parsed: tuple[dict[Path, str], dict[Path, ast.Module]],
) -> None:
    """키트·데모의 상태 쓰기 = 「옮길 자리」 목록(납품 묶음엔 `tools/` 가 없어 여기서)."""
    assert check_transitions.main([], transitions_parsed) == 0, capsys.readouterr().out


# --- 리뷰 6–9: 모듈 import·get_model 범위, scoped_* 별칭, 위치 인자, force_insert ---


@pytest.mark.parametrize(
    "code",
    [
        "from app import models\ndef f():\n    models.Outbox.objects.update(status='x')\n",
        "import app.models as m\ndef f():\n    m.Outbox.objects.update(status='x')\n",
        "from app import models as mm\ndef f():\n    mm.Outbox.objects.update(status='x')\n",
        (
            "from django.apps import apps\ndef f():\n"
            "    M = apps.get_model('kit_app', 'Outbox')\n    M.objects.update(status='x')\n"
        ),
        (
            "from django.apps import apps\n"
            "apps.get_model('kit_app.Outbox').objects.update(status='x')\n"
        ),
    ],
)
def test_scope_includes_module_import_and_get_model(tmp_path: Path, code: str) -> None:
    _tree(tmp_path)
    other = tmp_path / "other"
    other.mkdir()
    (other / "user.py").write_text(code)
    found = [(v.rule, v.model) for v in check_transitions.check_paths([tmp_path])]
    assert found == [("S001", "Outbox")]


def test_scope_includes_dynamic_get_model(tmp_path: Path) -> None:
    """모델 이름이 리터럴이 아닌 `get_model` — 대상일 수 있으니 범위에 넣는다(기본 거부)."""
    _tree(tmp_path)
    other = tmp_path / "other"
    other.mkdir()
    (other / "user.py").write_text(
        "from django.apps import apps\ndef f(name):\n"
        "    M = apps.get_model('kit_app', name)\n    M.objects.update(status='x')\n"
    )
    found = [(v.rule, v.model) for v in check_transitions.check_paths([tmp_path])]
    assert found == [("S001", "?")]


@pytest.mark.parametrize(
    ("code", "rule", "model"),
    [
        # scoped_* 별칭·모듈 속성
        (
            "from app.core.scoped import scoped_update as su\n"
            "def f():\n    su(Outbox.objects.all(), status='x')",
            "S001",
            "Outbox",
        ),
        (
            "from app.core import scoped\ndef f():\n"
            "    scoped.scoped_update(Outbox.objects.all(), status='x')",
            "S001",
            "Outbox",
        ),
        (
            "from app.core import scoped\ndef f(o):\n"
            "    scoped.scoped_bulk_update(Ticket, o, ['status'])",
            "S001",
            "Ticket",
        ),
        (
            "from app.core.scoped import scoped_bulk_update as sbu\ndef f(o):\n"
            "    sbu(Ticket, o, ['status'])",
            "S001",
            "Ticket",
        ),
        (
            "from app.core import scoped\ndef f(o):\n    scoped.scoped_bulk_create(Ticket, o)",
            "S001",
            "Ticket",
        ),
        (
            "def f():\n    su = scoped_update\n    su(Outbox.objects.all(), status='x')",
            "S001",
            "Outbox",
        ),
        # 위치 인자 쓰기
        ("def f(row: Outbox):\n    row.save(True)", "S003", "Outbox"),
        ("def f(row: Outbox):\n    Outbox.save(row)", "S003", "Outbox"),
        (
            "def f(row: Outbox):\n    Outbox.save(row, update_fields=['status'])",
            "S003",
            "Outbox",
        ),
        ("Outbox.objects.update({'status': 'x'})", "S001", "Outbox"),
        ("QuerySet.update(Outbox.objects.all(), status='x')", "S001", "Outbox"),
        ("def f(qs):\n    QuerySet.update(qs, status='x')", "S001", "?"),
        (
            "def f():\n    for row in Outbox._base_manager.all().iterator():\n"
            "        row.status = 'x'",
            "S002",
            "Outbox",
        ),
        # force_insert — 같은 객체·같은 표의 check_initial 만
        (
            "def f():\n    row = Ticket(note='x')\n    other = Ticket(note='y')\n"
            "    TICKET.check_initial('pending', other)\n    row.save(force_insert=True)",
            "S003",
            "Ticket",
        ),
        (
            "def f(m: Message):\n    row = Ticket(note='x')\n"
            "    TICKET.check_initial(m.status)\n    row.save(force_insert=True)",
            "S003",
            "Ticket",
        ),
        (
            "def f():\n    row = Ticket(note='x')\n"
            "    OTHER.check_initial('pending', row)\n    row.save(force_insert=True)",
            "S003",
            "Ticket",
        ),
        (
            "def f():\n    row = Ticket(note='x')\n    row.save(force_insert=True)\n"
            "    TICKET.check_initial('pending', row)",
            "S003",
            "Ticket",
        ),
        (
            "def f(status):\n    TICKET.check_initial(status)\n"
            "    row = Ticket(status=status)\n    row.save(force_insert=True)",
            "S003",
            "Ticket",
        ),
    ],
)
def test_review_bypasses_are_reported(tmp_path: Path, code: str, rule: str, model: str) -> None:
    assert (rule, model) in _found(tmp_path, code)


@pytest.mark.parametrize(
    "code",
    [
        (
            "def f():\n    row = Ticket(note='x')\n"
            "    TICKET.check_initial('pending', row)\n    row.save(force_insert=True)"
        ),
        (
            "def f():\n    row = Ticket(note='x')\n"
            "    TICKET.check_initial('pending', obj=row)\n    row.save(force_insert=True)"
        ),
        (
            "def f():\n    row = Ticket(note='x')\n    TICKET.check_initial(row.status)\n"
            "    row.save(force_insert=True)"
        ),
        "def f(m: Message):\n    Message.save(m)",
        "def f(book):\n    book.save(buffer, True)",
        "from app import models\ndef f():\n    models.Message.objects.update(status='x')",
    ],
)
def test_review_allowed_writes(tmp_path: Path, code: str) -> None:
    assert _found(tmp_path, code) == []
