"""코어 확장 정책·구조 규칙의 입구마다 성공·거부(M0.1 「공통 해석 경계」 입구 표, X01).

자리는 `notify.channel`. 거부 규칙 셋:
- `demo_smtp`: `DEMO_MODE` 인데 smtp 바인딩 → `DemoModeViolation`, SMTP 연결 0
- `fake_not_allowed`: 「fake 허용」(DEMO_MODE·ALLOW_FAKE·TESTING) 없이 fake 바인딩 →
  `FakeNotAllowed`, `DEBUG=True` 여도
- `unknown_adapter`: 이름표에 없는 어댑터 → `UnknownAdapter`(구조)

입구: HTTP 요청·워커(Outbox)·관리 명령(`kit_slots list`·셸)·system check(`check`·`check --deploy`)·
WSGI 기동·시험 override. bind·기록 조회·health·watchdog 은 X01 에 없다(X04·M14).
"""

from __future__ import annotations

import importlib
import io
import sys
from collections.abc import Iterator
from typing import Any

import pytest
from django.core import mail
from django.core.management import CommandError, call_command
from django.core.management.base import SystemCheckError
from django.http import HttpRequest, HttpResponse
from django.test import Client, override_settings
from django.urls import path

from sandcorp_kit.core import crypto, worker
from sandcorp_kit.core.checks import check_slots
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.errors import KitConfigError
from sandcorp_kit.core.ext import DemoModeViolation, FakeNotAllowed, TestingOnly, UnknownAdapter
from sandcorp_kit.core.models import Outbox, Tenant
from sandcorp_kit.core.signals import kit_ops_alert
from sandcorp_kit.notify import service, slots
from sandcorp_kit.notify.fake import FakeChannel
from sandcorp_kit.notify.models import Message, Template
from sandcorp_kit.notify.smtp import SmtpChannel
from tests.smtp import Server, scripted_smtp

FAKE_ALL = dict.fromkeys(("email", "sms", "lms", "alimtalk"), "fake")

# 규칙 → (설정 SANDCORP_KIT, DEBUG, 오류 클래스, check id)
RULES: dict[str, tuple[dict[str, Any], bool, type[Exception], str]] = {  # Any: 설정
    "demo_smtp": (
        {"DEMO_MODE": True, "SLOTS": {"notify.channel": {**FAKE_ALL, "email": "smtp"}}},
        False,
        DemoModeViolation,
        "kit_core.E152",
    ),
    "fake_not_allowed": (
        {"TESTING": False, "SLOTS": {"notify.channel": FAKE_ALL}},
        True,
        FakeNotAllowed,
        "kit_core.E152",
    ),
    "unknown_adapter": (
        {"SLOTS": {"notify.channel": {"email": "pigeon"}}},
        False,
        UnknownAdapter,
        "kit_core.E151",
    ),
}
# 통과하는 설정: 공개 데모(전부 fake) / 운영(email smtp, 나머지 기본)
GOOD: dict[str, dict[str, Any]] = {  # Any: 설정
    "demo_fake": {"DEMO_MODE": True, "SLOTS": {"notify.channel": FAKE_ALL}},
    "live_smtp": {
        "TESTING": False,
        # 데모의 보관 정책(학생 파기)이 있으니 운영은 원장 바인딩·암호화 키가 있어야 한다
        "CRYPTO": {"KEYS": f"k1:{crypto.new_key()}", "INDEX_KEY": f"i1:{crypto.new_key()}"},
        "SLOTS": {
            "notify.channel": {"email": "smtp"},
            "privacy.ledger": "local",
            "storage.backend": "local",
            "payments.gateway": {"toss": "toss", "portone": "portone"},
        },
        "ADAPTERS": {
            "privacy.ledger": {
                "local": {"default": {"ID": "ledger", "OPTIONS": {"ROOT": "/srv/ledger"}}}
            },
            "storage.backend": {
                "local": {"default": {"ID": "files", "OPTIONS": {"ROOT": "/srv/files"}}}
            },
            "payments.gateway": {
                "toss": {
                    "default": {
                        "ID": "toss-live",
                        "OPTIONS": {"SECRET_KEY": "sk", "CLIENT_KEY": "ck", "MERCHANT_ID": "mid"},
                    }
                },
                "portone": {
                    "default": {
                        "ID": "portone-live",
                        "OPTIONS": {
                            "API_SECRET": "ps",
                            "STORE_ID": "store-1",
                            "CHANNEL_KEY": "ck",
                            "WEBHOOK_SECRET": "whsec_cG9ydG9uZQ==",
                        },
                    }
                },
            },
        },
    },
}
# kit_slack.E001 — 데모 앱 목록에 slack 이 있어 필수 설정이 있어야 점검이 통과한다(문서 예시 값)
SLACK_SETTINGS = {
    "SIGNING_SECRET": "8f742231b10e8888abcd99yyyzzz85a5",
    "REDIRECT_URI": "https://app.example.test/cb",
}
# kit_mailbox.E001 — 데모 앱 목록에 mailbox 가 있어 필수 설정이 있어야 점검이 통과한다(문서 예시 값)
MAILBOX_LIVE_ADAPTER = {
    "http": {
        "default": {
            "ID": "mail-live",
            "OPTIONS": {
                "MICROSOFT_CLIENT_ID": "00000000-0000-0000-0000-000000000000",
                "MICROSOFT_CLIENT_SECRET": "client-secret-example",
            },
        }
    }
}
MAILBOX_SETTINGS = {
    "REDIRECT_URI": "https://app.example.test/kit/mailbox/oauth/callback/",
    "RETURN_URL": "https://app.example.test/settings/mailbox",
}
GOOD = {
    name: {
        **kit,
        "SLACK": SLACK_SETTINGS,
        "MAILBOX": MAILBOX_SETTINGS,
        # 운영(fake 가 꺼진 곳)은 메일함 공급자를 묶어야 한다(바인딩이 없으면 암묵 fake 라 E152)
        **(
            {
                "SLOTS": {**kit["SLOTS"], "mailbox.provider": "http"},
                "ADAPTERS": {**kit["ADAPTERS"], "mailbox.provider": MAILBOX_LIVE_ADAPTER},
            }
            if not kit.get("DEMO_MODE")
            else {}
        ),
    }
    for name, kit in GOOD.items()
}


@pytest.fixture
def smtp(monkeypatch: pytest.MonkeyPatch) -> Iterator[Server]:
    with scripted_smtp(monkeypatch) as server:
        yield server


@pytest.fixture
def alerts() -> Iterator[list[str]]:
    seen: list[str] = []

    def receiver(sender: object, boundary: str, **_: object) -> None:
        seen.append(boundary)

    kit_ops_alert.connect(receiver, weak=False, dispatch_uid="ext-entrances")
    yield seen
    kit_ops_alert.disconnect(dispatch_uid="ext-entrances")


@pytest.fixture
def made(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """만든 어댑터 인스턴스(클래스 이름) — 거부된 해석은 0."""
    seen: list[str] = []
    for cls in (SmtpChannel, FakeChannel):
        original = cls.__init__

        def counted(self: Any, *args: Any, __original: Any = original, **kwargs: Any) -> None:
            seen.append(type(self).__name__)
            __original(self, *args, **kwargs)

        monkeypatch.setattr(cls, "__init__", counted)
    return seen


def _send_view(request: HttpRequest) -> HttpResponse:
    """요청 처리 중 해석 — 키트 HTTP 경계가 설정 오류를 500 `internal_error` 로."""
    slots.channel.resolve("email")
    return HttpResponse("sent")


urlpatterns = [path("send", _send_view)]


# --- HTTP ---


@pytest.mark.django_db
@pytest.mark.urls(__name__)
@pytest.mark.parametrize("rule", sorted(RULES))
def test_http_refuses(rule: str, smtp: Server, made: list[str], alerts: list[str]) -> None:
    kit, debug, _, _ = RULES[rule]
    with override_settings(SANDCORP_KIT=kit, DEBUG=debug):
        response = Client(raise_request_exception=False).get("/send")
    assert response.status_code == 500
    assert response.json()["error"] == "internal_error"
    assert (made, smtp.timeouts, alerts) == ([], [], ["http"])


@pytest.mark.django_db
@pytest.mark.urls(__name__)
@pytest.mark.parametrize("good", sorted(GOOD))
def test_http_passes(good: str, made: list[str]) -> None:
    with override_settings(SANDCORP_KIT=GOOD[good]):
        response = Client().get("/send")
    assert response.status_code == 200
    assert made == (["FakeChannel"] if good == "demo_fake" else ["SmtpChannel"])


# --- 워커(Outbox) ---


@pytest.fixture
def tenant(db: None) -> Iterator[Tenant]:
    tenant = Tenant.objects.create(slug="hanbit", name="한빛")
    with with_tenant(tenant):
        Template(key="hello", channel="email", subject="안내", body="안녕하세요").save()
        yield tenant


@pytest.mark.parametrize("rule", sorted(RULES))
def test_worker_refuses(
    rule: str, tenant: Tenant, smtp: Server, made: list[str], alerts: list[str]
) -> None:
    kit, debug, error, _ = RULES[rule]
    message = service.send("hello", to="a@academy.test")
    with override_settings(SANDCORP_KIT=kit, DEBUG=debug):
        tally = worker.run_once("w")
    assert tally.dead == 1
    message.refresh_from_db()
    row = Outbox.objects.get()
    assert (message.status, row.status) == (Message.Status.FAILED, Outbox.Status.DEAD)
    assert error.__name__ in message.error
    assert (made, smtp.timeouts, mail.outbox) == ([], [], [])
    assert alerts and alerts[0].startswith("worker")


@pytest.mark.parametrize("good", sorted(GOOD))
def test_worker_passes(good: str, tenant: Tenant, smtp: Server) -> None:
    message = service.send("hello", to="a@academy.test")
    with override_settings(SANDCORP_KIT=GOOD[good]):
        assert worker.run_once("w").done == 1
    message.refresh_from_db()
    assert message.status in (Message.Status.ACCEPTED, Message.Status.DELIVERED)


# --- 관리 명령 ---


@pytest.mark.parametrize("rule", sorted(RULES))
def test_kit_slots_list_exits_1(rule: str, made: list[str], alerts: list[str]) -> None:
    kit, debug, _, _ = RULES[rule]
    out = io.StringIO()
    with override_settings(SANDCORP_KIT=kit, DEBUG=debug), pytest.raises(CommandError) as raised:
        call_command("kit_slots", "list", stdout=out)
    assert raised.value.returncode == 1
    assert "notify.channel\temail" in out.getvalue()  # 표는 다 낸 뒤 끝낸다
    assert (made, alerts) == ([], ["cli"])


@pytest.mark.parametrize("good", sorted(GOOD))
def test_kit_slots_list_passes(good: str, made: list[str]) -> None:
    out = io.StringIO()
    with override_settings(SANDCORP_KIT=GOOD[good]):
        call_command("kit_slots", "list", stdout=out)
    rows = {
        line.split("\t")[1]: line.split("\t")
        for line in out.getvalue().splitlines()
        if line.startswith("notify.channel\t")
    }
    email = rows["email"]
    assert email[2:6] == (
        ["fake", "default", "settings", "true"]
        if good == "demo_fake"
        else ["smtp", "default", "settings", "false"]
    )
    assert rows["sms"][4] == ("settings" if good == "demo_fake" else "default")
    assert "slot:notify.channel\t3" in out.getvalue()
    assert made == []  # 목록은 어댑터를 만들지 않는다


@pytest.mark.parametrize("rule", sorted(RULES))
def test_shell_resolve_refuses(rule: str, smtp: Server, made: list[str]) -> None:
    """셸(관리 명령)의 해석도 같은 경계 — 인스턴스·SMTP 연결 0."""
    kit, debug, error, _ = RULES[rule]
    code = "from sandcorp_kit.notify import slots; slots.channel.resolve('email')"
    with override_settings(SANDCORP_KIT=kit, DEBUG=debug), pytest.raises(error):
        call_command("shell", command=code)
    assert (made, smtp.timeouts) == ([], [])


# --- system check ---


@pytest.mark.parametrize("rule", sorted(RULES))
@pytest.mark.parametrize("deploy", [False, True])
def test_check_refuses(rule: str, deploy: bool) -> None:
    kit, debug, _, check_id = RULES[rule]
    with override_settings(SANDCORP_KIT=kit, DEBUG=debug):
        assert check_id in {m.id for m in check_slots()}
        args = ["--deploy"] if deploy else []
        with pytest.raises(SystemCheckError, match=check_id):
            call_command("check", *args, stdout=io.StringIO(), stderr=io.StringIO())


@pytest.mark.parametrize("good", sorted(GOOD))
def test_check_passes(good: str) -> None:
    with override_settings(SANDCORP_KIT=GOOD[good]):
        assert check_slots() == []


# --- WSGI 기동(check 를 돌지 않는 gunicorn) ---


def _load_wsgi() -> object:
    sys.modules.pop("sandcorp_kit.core.wsgi", None)
    try:
        return importlib.import_module("sandcorp_kit.core.wsgi").application
    finally:
        sys.modules.pop("sandcorp_kit.core.wsgi", None)


@pytest.mark.parametrize("rule", sorted(RULES))
def test_wsgi_refuses(rule: str, made: list[str]) -> None:
    kit, debug, _, check_id = RULES[rule]
    with override_settings(SANDCORP_KIT=kit, DEBUG=debug), pytest.raises(KitConfigError) as raised:
        _load_wsgi()
    assert check_id in str(raised.value)
    assert made == []


@pytest.mark.parametrize("good", sorted(GOOD))
def test_wsgi_starts(good: str) -> None:
    from django.core.handlers.wsgi import WSGIHandler

    with override_settings(SANDCORP_KIT=GOOD[good]):
        assert isinstance(_load_wsgi(), WSGIHandler)


# --- ASGI 기동(check 를 돌지 않는 uvicorn·daphne) ---


def _load_asgi() -> object:
    sys.modules.pop("sandcorp_kit.core.asgi", None)
    try:
        return importlib.import_module("sandcorp_kit.core.asgi").application
    finally:
        sys.modules.pop("sandcorp_kit.core.asgi", None)


@pytest.mark.parametrize("rule", sorted(RULES))
def test_asgi_refuses(rule: str, made: list[str]) -> None:
    kit, debug, _, check_id = RULES[rule]
    with override_settings(SANDCORP_KIT=kit, DEBUG=debug), pytest.raises(KitConfigError) as raised:
        _load_asgi()
    assert check_id in str(raised.value)
    assert made == []


@pytest.mark.parametrize("good", sorted(GOOD))
def test_asgi_starts(good: str) -> None:
    from django.core.handlers.asgi import ASGIHandler

    with override_settings(SANDCORP_KIT=GOOD[good]):
        assert isinstance(_load_asgi(), ASGIHandler)


# --- 시험 override ---


def test_override_outside_testing_refused() -> None:
    fake = FakeChannel()
    with (
        override_settings(SANDCORP_KIT={"TESTING": False, "ALLOW_FAKE": True}),
        pytest.raises(TestingOnly),
        slots.channel.override({"email": fake}),
    ):
        pass


def test_override_real_in_demo_mode_refused() -> None:
    from tests.channels import smtp_channel

    real = smtp_channel()
    with (
        override_settings(SANDCORP_KIT={"DEMO_MODE": True}),
        pytest.raises(DemoModeViolation),
        slots.channel.override({"email": real}),
    ):
        pass


def test_override_policy_rechecked_after_start(made: list[str]) -> None:
    """override 로 넣은 fake 도 해석 때 정책을 다시 본다 — 들어간 뒤 「fake 허용」이 꺼지면 거부."""
    fake = FakeChannel()
    with slots.channel.override({"email": fake}):
        assert slots.channel.resolve("email") is fake
        with override_settings(SANDCORP_KIT={"TESTING": False}), pytest.raises(FakeNotAllowed):
            slots.channel.resolve("email")
