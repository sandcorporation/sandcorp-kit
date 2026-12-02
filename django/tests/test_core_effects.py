"""구독자 효과 입구 가드(M0.2 ⑤ 「구독자 효과」·입구 표 「직접 효과」) — Y17 ⓓ.

구독자 → 다른 모듈의 도우미(`tests/effect_helpers.py`) → 효과 입구 → `SubscriberSideEffect`
(행 `dead` + 운영 알림, 처리 표 행 없음, 효과 0). 같은 도우미를 배달 밖에서 부르면 통과.
"""

from __future__ import annotations

import importlib.util
import subprocess
import sys
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from types import ModuleType

import django
import pytest
from django.core import mail
from django.core.mail.backends.base import BaseEmailBackend
from django.test import override_settings

from sandcorp_kit.ai.providers import FakeProvider
from sandcorp_kit.ai.slots import llm_provider
from sandcorp_kit.core import events, worker
from sandcorp_kit.core.checks import check_mail_guarded, mail_guard_problems
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.effects import (
    SubscriberSideEffect,
    current_delivery,
    delivering,
    guard_effect,
)
from sandcorp_kit.core.errors import KitConfigError
from sandcorp_kit.core.events import EventEnvelope, emit, subscriber
from sandcorp_kit.core.ext.testing import for_this_test
from sandcorp_kit.core.mail import GUARDED_BACKEND, GuardedBackend
from sandcorp_kit.core.models import Outbox, ProcessedEvent, Tenant
from sandcorp_kit.core.outbound.testing import FakeNetwork
from sandcorp_kit.core.signals import kit_ops_alert
from sandcorp_kit.notify import slots
from sandcorp_kit.notify.fake import FakeChannel
from tests import effect_helpers as helpers

ROOT = Path(__file__).resolve().parents[2]
DJANGO = ROOT / "django"
NAME = "sheets.import.committed"
NEXT = "demo.import_summary"  # 등록된 후속 topic(데모)
LOCMEM = "django.core.mail.backends.locmem.EmailBackend"


@dataclass
class World:
    """효과를 센다 — 막혔으면 0 이어야 한다."""

    net: FakeNetwork
    channel: FakeChannel
    model: FakeProvider
    alerts: list[str] = field(default_factory=list)

    def effects(self) -> int:
        return (
            len(mail.outbox)
            + len(self.net.calls)
            + len(self.channel.sent)
            + len(self.model.requests)
        )


@pytest.fixture
def world(monkeypatch: pytest.MonkeyPatch) -> Iterator[World]:
    for_this_test(events.SUBSCRIBERS.override({}, clear=True))
    net = FakeNetwork({"api.vendor.example": ["93.184.215.14"]})
    net.reply(helpers.URL, json={"ok": True})
    found = World(net, FakeChannel(), FakeProvider())

    def alert(sender: object, boundary: str, **kwargs: object) -> None:
        found.alerts.append(boundary)

    kit_ops_alert.connect(alert, weak=False)
    try:
        with (
            slots.channel.override({"sms": found.channel}),
            llm_provider.override({"fake": found.model}),
        ):
            yield found
    finally:
        kit_ops_alert.disconnect(alert)


@pytest.fixture
def hanbit(db: None) -> Tenant:
    return Tenant.objects.create(slug="hanbit", name="한빛")


def _effects(w: World) -> dict[str, Callable[[], object]]:
    """도우미 경유 효과 — 이름 → 부르기."""
    return {
        "send_mail": helpers.mail_by_send_mail,
        "EmailMessage.send": helpers.mail_by_message,
        "전송기 fetch": lambda: helpers.fetch(w.net.public()),
        "channel_for": lambda: helpers.resolve_channel("sms"),
        "provider": lambda: helpers.resolve_provider("fake"),
    }


EFFECTS = ["send_mail", "EmailMessage.send", "전송기 fetch", "channel_for", "provider"]


@pytest.mark.parametrize("effect", EFFECTS)
def test_effect_through_helper_in_subscriber_is_refused(
    world: World, hanbit: Tenant, effect: str
) -> None:
    call = _effects(world)[effect]

    @subscriber(NAME, group="t.effect")
    def bad(envelope: EventEnvelope) -> None:
        call()

    with with_tenant(hanbit):
        emit(NAME, payload={"job": 1})
    worker.run_once("w1")
    row = Outbox.objects.get(topic=events.TOPIC)
    assert row.status == "dead"
    assert "SubscriberSideEffect" in row.last_error
    assert world.effects() == 0
    assert ProcessedEvent.objects.count() == 0  # 롤백 — 고쳐 재큐하면 다시 배달된다
    assert world.alerts == ["worker outbox:core.event"]


@pytest.mark.parametrize("effect", EFFECTS)
def test_same_helper_outside_delivery_passes(world: World, effect: str) -> None:
    _effects(world)[effect]()
    if effect in ("send_mail", "EmailMessage.send"):
        assert len(mail.outbox) == 1
    if effect == "전송기 fetch":
        assert len(world.net.calls) == 1
    assert world.alerts == []


def test_held_channel_and_provider_are_refused_too(world: World) -> None:
    """해석 결과를 미리 쥔 코드 — `send`·`complete` 도 표지를 본다."""
    held_channel = helpers.resolve_channel("sms")
    held_model = helpers.resolve_provider("fake")
    with delivering("t.held", "k"):
        with pytest.raises(SubscriberSideEffect):
            held_channel.send(object())  # type: ignore[arg-type]
        with pytest.raises(SubscriberSideEffect):
            helpers.complete(held_model)
    helpers.complete(held_model)
    assert len(world.model.requests) == 1
    assert world.channel.sent == []


def test_guard_marker_is_scoped_to_the_delivery() -> None:
    assert current_delivery() is None
    guard_effect("밖")
    with pytest.raises(RuntimeError), delivering("t.g", "k"):
        assert current_delivery() is not None
        raise RuntimeError
    assert current_delivery() is None
    assert issubclass(SubscriberSideEffect, KitConfigError)
    assert events.SubscriberSideEffect is SubscriberSideEffect


def test_follow_up_is_allowed_in_subscriber(world: World, hanbit: Tenant) -> None:
    @subscriber(NAME, group="t.ok")
    def good(envelope: EventEnvelope) -> None:
        events.follow_up(NEXT, {"job": 1}, name="next")

    with with_tenant(hanbit):
        envelope = emit(NAME, payload={"job": 1})
    worker.run_once("w1")
    nxt = Outbox.objects.get(topic=NEXT)
    assert nxt.idempotency_key == f"t.ok:{envelope.key('t.ok')}:next"
    assert Outbox.objects.get(topic=events.TOPIC).status == "done"


# --- 메일 기본 연결 GuardedBackend · kit_core.E141 ---


def _mail_backend(path: str) -> override_settings:
    if django.VERSION >= (6, 1):
        return override_settings(MAILERS={"default": {"BACKEND": path}})
    return override_settings(EMAIL_BACKEND=path)


def test_guarded_mail_has_no_e141_and_reads_no_database() -> None:
    """DB 표지 없이 돈다(DB 를 읽으면 pytest-django 가 막는다) — 빈 DB 의 migrate 를 막지 않는다."""
    assert check_mail_guarded() == []


def test_unwrapped_mail_backend_is_e141() -> None:
    with _mail_backend(LOCMEM):
        problems = mail_guard_problems()
    assert [p.id for p in problems] == ["kit_core.E141"]


def test_inner_backend_must_not_be_the_guard(settings: object) -> None:
    from django.conf import settings as conf

    kit = {**conf.SANDCORP_KIT, "EMAIL_BACKEND": GUARDED_BACKEND}
    with override_settings(SANDCORP_KIT=kit):
        assert [p.id for p in mail_guard_problems()] == ["kit_core.E141"]
        with pytest.raises(KitConfigError):
            GuardedBackend()


def test_guarded_backend_passes_through_to_inner() -> None:
    connection = GuardedBackend()
    with connection:
        helpers.mail_by_send_mail()
    assert len(mail.outbox) == 1
    assert type(connection.inner).__module__ == "django.core.mail.backends.locmem"


def test_guarded_backend_is_a_base_email_backend() -> None:
    assert isinstance(GuardedBackend(), BaseEmailBackend)


def test_guarded_backend_enter_closes_when_open_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    connection = GuardedBackend()
    closed: list[bool] = []

    def broken_open() -> None:
        raise OSError("연결 실패")

    monkeypatch.setattr(connection.inner, "open", broken_open)
    monkeypatch.setattr(connection.inner, "close", lambda: closed.append(True))
    with pytest.raises(OSError), connection:
        pass
    assert closed == [True]


# --- 정적 검사: tools/check_effects.py · ruff banned-api ---


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("check_effects", ROOT / "tools/check_effects.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


check_effects = _load()


def _rules(tmp_path: Path, code: str, name: str = "subscribers.py") -> list[str]:
    (tmp_path / name).write_text(code)
    return [v.rule for v in check_effects.check_paths([tmp_path])]


@pytest.mark.parametrize(
    ("code", "rule"),
    [
        ("get_connection(backend='x.Backend')", "F001"),
        ("mail.get_connection('x.Backend')", "F001"),
        ("from sandcorp_kit.core.outbound import transport", "F002"),
        ("from sandcorp_kit.core import outbound", "F002"),
        ("import sandcorp_kit.core.outbound.transport", "F002"),
        ("from sandcorp_kit.notify.slots import channel", "F002"),
        ("from sandcorp_kit.notify import solapi", "F002"),
        ("from sandcorp_kit.ai.providers import FakeProvider", "F002"),
        ("from sandcorp_kit.ai.slots import llm_provider", "F002"),
        ("from django.core.mail import send_mail", "F002"),
        ("import smtplib", "F002"),
        ("import httpx", "F002"),
    ],
)
def test_effect_path_is_reported(tmp_path: Path, code: str, rule: str) -> None:
    assert _rules(tmp_path, code) == [rule]


@pytest.mark.parametrize(
    ("code", "name"),
    [
        ("from django.core.mail import send_mail", "followups.py"),
        ("get_connection()", "mailer.py"),
        ("from sandcorp_kit.core.events import follow_up, subscriber", "subscribers.py"),
        ("from .models import Booking", "subscribers.py"),
        ("import smtplib  # check_effects: allow — 시험", "subscribers.py"),
    ],
)
def test_allowed_path_is_not_reported(tmp_path: Path, code: str, name: str) -> None:
    assert _rules(tmp_path, code, name) == []


def test_kit_and_demo_have_no_violations() -> None:
    assert check_effects.check_paths([DJANGO / "src", DJANGO / "example"]) == []


@pytest.mark.parametrize(
    "code",
    [
        "import smtplib\nsmtplib.SMTP('h')",
        "from smtplib import SMTP_SSL",
        "import smtplib\nsmtplib.LMTP('h')",
    ],
)
def test_ruff_bans_direct_smtp(code: str) -> None:
    ruff = Path(sys.executable).parent / "ruff"
    done = subprocess.run(
        [
            str(ruff),
            "check",
            "--select",
            "TID251",
            "--stdin-filename",
            "src/sandcorp_kit/notify/sample.py",
            "-",
        ],
        input=code,
        capture_output=True,
        text=True,
        cwd=DJANGO,
        check=False,
    )
    assert "TID251" in done.stdout, done.stdout + done.stderr


def test_ruff_allows_smtp_exceptions() -> None:
    ruff = Path(sys.executable).parent / "ruff"
    done = subprocess.run(
        [str(ruff), "check", "--select", "TID251", "--stdin-filename", "src/x/y.py", "-"],
        input="import smtplib\ntry:\n    pass\nexcept smtplib.SMTPException:\n    pass\n",
        capture_output=True,
        text=True,
        cwd=DJANGO,
        check=False,
    )
    assert done.returncode == 0, done.stdout
