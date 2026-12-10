"""AI 제공자 Slot(`ai.provider`)의 정책·구조 규칙 — 입구마다 성공·거부(M0.1 입구 표, X02).

거부 규칙 셋(바인딩은 `AI.ROUTES` 가 부르는 이름 — `default="same_name"`):
- `demo_remote`: `DEMO_MODE` 인데 경로가 anthropic → `DemoModeViolation`, 인스턴스 0
- `fake_not_allowed`: 「fake 허용」 없이 경로가 fake → `FakeNotAllowed`, `DEBUG=True` 여도
- `unknown_adapter`: `SLOTS["ai.provider"]` 가 이름표에 없는 어댑터 → `UnknownAdapter`(구조)

입구: HTTP 요청·관리 명령(`kit_slots list`·`kit_check`·셸)·system check·WSGI 기동·시험 override.
워커(`ai.rules`)는 `test_ai_rules.py::test_worker_refuses_misconfigured_provider`, health 는
`test_core_ext_health.py`, 데모 HTTP 는 `example/tests/test_dashboard_ai.py`. bind·기록 조회는 X04.
"""

from __future__ import annotations

import importlib
import io
import sys
from collections.abc import Iterator
from typing import Any, cast

import pytest
from django.core.management import CommandError, call_command
from django.core.management.base import SystemCheckError
from django.http import HttpRequest, HttpResponse
from django.test import Client, override_settings
from django.urls import path

from sandcorp_kit.ai import service
from sandcorp_kit.ai.budget import route
from sandcorp_kit.ai.models import AiRun
from sandcorp_kit.ai.prompts import _defaults, default_prompt
from sandcorp_kit.ai.providers import AnthropicProvider, FakeProvider, OpenAIProvider
from sandcorp_kit.ai.slots import llm_provider
from sandcorp_kit.core import crypto
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.errors import KitConfigError
from sandcorp_kit.core.ext import (
    AccountRef,
    AdapterOutsideBoundary,
    DemoModeViolation,
    FakeNotAllowed,
    SlotMisconfigured,
    TestingOnly,
    UnknownAdapter,
    UnknownKey,
)
from sandcorp_kit.core.ext.testing import accounts
from sandcorp_kit.core.models import Tenant
from sandcorp_kit.core.principal import Principal
from sandcorp_kit.core.signals import kit_ops_alert

FAKE_NOTIFY = {"notify.channel": dict.fromkeys(("email", "sms", "lms", "alimtalk"), "fake")}


def ai(name: str) -> dict[str, Any]:  # Any: 설정
    """`AI`(경로)와 `USAGE`(단가표) — 설정 사전에 `**` 로 펼친다."""
    return {
        "AI": {"ROUTES": {"summary.daily": [f"{name}:m"]}},
        "USAGE": {"PRICES": {f"{name}:m": {"input": 1, "output": 1}}},
    }


# 규칙 → (설정 SANDCORP_KIT, DEBUG, 오류 클래스, check id)
RULES: dict[str, tuple[dict[str, Any], bool, type[Exception], str]] = {  # Any: 설정
    "demo_remote": (
        {"DEMO_MODE": True, "SLOTS": FAKE_NOTIFY, **ai("anthropic")},
        False,
        DemoModeViolation,
        "kit_core.E152",
    ),
    "fake_not_allowed": (
        {"TESTING": False, **ai("fake")},
        True,
        FakeNotAllowed,
        "kit_core.E152",
    ),
    "unknown_adapter": (
        {**ai("anthropic"), "SLOTS": {"ai.provider": {"anthropic": "pigeon"}}},
        False,
        UnknownAdapter,
        "kit_core.E151",
    ),
}
# 운영 설정은 저장소·결제도 묶는다(`storage.backend`·`payments.gateway` 는 기본이 없어 묶지
# 않으면 E152)
LIVE_STORAGE_SLOT: dict[str, Any] = {  # Any: 설정
    "privacy.ledger": "local",
    "storage.backend": "local",
    "payments.gateway": {"toss": "toss", "portone": "portone"},
}
LIVE_STORAGE: dict[str, Any] = {  # Any: 설정
    "privacy.ledger": {"local": {"default": {"ID": "ledger", "OPTIONS": {"ROOT": "/srv/ledger"}}}},
    "storage.backend": {"local": {"default": {"ID": "files", "OPTIONS": {"ROOT": "/srv/files"}}}},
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
}
# 데모의 보관 정책(학생 파기)이 있어 운영은 원장 바인딩(위)과 암호화 키가 있어야 한다
LIVE_CRYPTO = {"KEYS": f"k1:{crypto.new_key()}", "INDEX_KEY": f"i1:{crypto.new_key()}"}
# 통과: 공개 데모(fake) / 운영(anthropic 계정) / 운영(별칭 이름 `mine` 을 openai 의 `main` 계정에)
GOOD: dict[str, dict[str, Any]] = {  # Any: 설정
    "demo_fake": {"DEMO_MODE": True, "SLOTS": FAKE_NOTIFY, **ai("fake")},
    "live_remote": {
        "TESTING": False,
        "CRYPTO": LIVE_CRYPTO,
        **ai("anthropic"),
        "SLOTS": LIVE_STORAGE_SLOT,
        "ADAPTERS": accounts("ai.provider", {"anthropic": {"API_KEY": "k-a"}}) | LIVE_STORAGE,
    },
    "live_alias": {
        "TESTING": False,
        "CRYPTO": LIVE_CRYPTO,
        **ai("mine"),
        "SLOTS": {"ai.provider": {"mine": {"adapter": "openai", "account": "main"}}}
        | LIVE_STORAGE_SLOT,
        "ADAPTERS": {"ai.provider": {"openai": {"main": {"ID": "org-main", "OPTIONS": {}}}}}
        | LIVE_STORAGE,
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
def alerts() -> Iterator[list[str]]:
    seen: list[str] = []

    def receiver(sender: object, boundary: str, **_: object) -> None:
        seen.append(boundary)

    kit_ops_alert.connect(receiver, weak=False, dispatch_uid="ai-entrances")
    yield seen
    kit_ops_alert.disconnect(dispatch_uid="ai-entrances")


@pytest.fixture
def made(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """만든 제공자 인스턴스(클래스 이름) — 거부된 해석은 0."""
    seen: list[str] = []
    for cls in (AnthropicProvider, OpenAIProvider, FakeProvider):
        original = cls.__init__

        def counted(self: Any, *args: Any, __original: Any = original, **kwargs: Any) -> None:
            seen.append(type(self).__name__)
            __original(self, *args, **kwargs)

        monkeypatch.setattr(cls, "__init__", counted)
    return seen


def _resolve_view(request: HttpRequest) -> HttpResponse:
    """요청 처리 중 해석 — 용도 경로의 첫 제공자(서비스 `run` 과 같은 해석)."""
    found = llm_provider.resolve(route("summary.daily")[0].provider)
    return HttpResponse(type(found).__name__)


urlpatterns = [path("resolve", _resolve_view)]


# --- 해석 자체 ---


def test_each_resolve_makes_a_new_instance_and_unknown_name_is_key_error() -> None:
    assert llm_provider.resolve("fake") is not llm_provider.resolve("fake")
    with pytest.raises(UnknownKey) as raised:
        llm_provider.resolve("mistral")
    assert isinstance(raised.value, KeyError)


def test_alias_binding_pins_the_named_account() -> None:
    with override_settings(SANDCORP_KIT=GOOD["live_alias"]):
        found = llm_provider.resolve("mine")
    assert isinstance(found, OpenAIProvider)
    assert found.account == AccountRef("ai.provider", "openai", "main", "org-main")


@pytest.mark.django_db
def test_config_error_leaves_no_run_or_reservation(made: list[str]) -> None:
    """해석은 예약·기록 전에 — 설정 오류면 `AiRun` 행도 예약액도 없다."""
    kit, _, error, _ = RULES["demo_remote"]
    tenant = Tenant.objects.create(slug="hanbit", name="한빛")
    who = Principal(iss="kit", sub="sys", kind="system", via="job", tenant_id=tenant.pk)
    kit = {**kit, "AI": {**kit["AI"], "ROUTES": {"entrance.probe": ["anthropic:m"]}}}
    default_prompt("entrance.probe", template="hi")
    try:
        with override_settings(SANDCORP_KIT=kit), with_tenant(tenant), pytest.raises(error):
            service.run(who, "entrance.probe", variables={})
    finally:
        _defaults.pop("entrance.probe", None)
    with with_tenant(tenant):
        assert AiRun.objects.count() == 0
    assert made == []


# --- HTTP ---


@pytest.mark.django_db
@pytest.mark.urls(__name__)
@pytest.mark.parametrize("rule", sorted(RULES))
def test_http_refuses(rule: str, made: list[str], alerts: list[str]) -> None:
    kit, debug, _, _ = RULES[rule]
    with override_settings(SANDCORP_KIT=kit, DEBUG=debug):
        response = Client(raise_request_exception=False).get("/resolve")
    assert (response.status_code, response.json()["error"]) == (500, "internal_error")
    assert (made, alerts) == ([], ["http"])


@pytest.mark.django_db
@pytest.mark.urls(__name__)
@pytest.mark.parametrize("good", sorted(GOOD))
def test_http_passes(good: str) -> None:
    with override_settings(SANDCORP_KIT=GOOD[good]):
        response = Client().get("/resolve")
    assert response.status_code == 200
    assert (
        response.content.decode()
        == {
            "demo_fake": "FakeProvider",
            "live_remote": "AnthropicProvider",
            "live_alias": "OpenAIProvider",
        }[good]
    )


# --- 관리 명령 ---


@pytest.mark.django_db
@pytest.mark.parametrize("command", ["kit_slots", "kit_check"])
@pytest.mark.parametrize("rule", sorted(RULES))
def test_command_exits_1(command: str, rule: str, made: list[str]) -> None:
    kit, debug, _, _ = RULES[rule]
    args = ["list"] if command == "kit_slots" else []
    out, err = io.StringIO(), io.StringIO()
    with override_settings(SANDCORP_KIT=kit, DEBUG=debug), pytest.raises(CommandError):
        call_command(command, *args, stdout=out, stderr=err)
    shown = out.getvalue() + err.getvalue()
    assert "ai.provider" in shown
    assert made == []


@pytest.mark.django_db
@pytest.mark.parametrize("rule", sorted(RULES))
def test_kit_check_health_is_unknown_without_making(rule: str, made: list[str]) -> None:
    """health 입구 — 거부된 바인딩은 만들지 않고 `unknown` 에 경계 사유(바깥 호출 없음)."""
    kit, debug, error, _ = RULES[rule]
    out, err = io.StringIO(), io.StringIO()
    with override_settings(SANDCORP_KIT=kit, DEBUG=debug), pytest.raises(CommandError):
        call_command("kit_check", "--health", stdout=out, stderr=err)
    [row] = [
        line.split("\t") for line in out.getvalue().splitlines() if line.startswith("ai.provider\t")
    ]
    reason = {  # type 키 — RULES 의 오류 클래스
        DemoModeViolation: "DEMO_MODE 에서 fake 아닌 어댑터 'anthropic'",
        FakeNotAllowed: "fake 어댑터 'fake' — DEMO_MODE·ALLOW_FAKE 가 꺼져 있다",
        UnknownAdapter: "모르는 어댑터 'pigeon'",
    }[cast(type[SlotMisconfigured], error)]
    assert row[3] == "unknown" and reason in row[4]
    assert f"경고: {chr(9).join(row)}" in err.getvalue()
    assert made == []


@pytest.mark.django_db
@pytest.mark.parametrize("good", sorted(GOOD))
def test_kit_slots_list_shows_route_bindings(good: str, made: list[str]) -> None:
    out = io.StringIO()
    with override_settings(SANDCORP_KIT=GOOD[good]):
        call_command("kit_slots", "list", stdout=out)
        call_command("kit_check", stdout=io.StringIO())
    [row] = [
        line.split("\t") for line in out.getvalue().splitlines() if line.startswith("ai.provider\t")
    ]
    assert (
        row[:6]
        == {
            "demo_fake": ["ai.provider", "fake", "fake", "default", "default", "true"],
            "live_remote": ["ai.provider", "anthropic", "anthropic", "default", "default", "false"],
            "live_alias": ["ai.provider", "mine", "openai", "main", "settings", "false"],
        }[good]
    )
    assert made == []  # 목록·점검은 만들지 않는다


@pytest.mark.django_db
@pytest.mark.parametrize("rule", sorted(RULES))
def test_shell_resolve_refuses(rule: str, made: list[str]) -> None:
    kit, debug, error, _ = RULES[rule]
    code = "from sandcorp_kit.ai.slots import llm_provider; llm_provider.resolve('anthropic')"
    if rule == "fake_not_allowed":
        code = code.replace("'anthropic'", "'fake'")
    with override_settings(SANDCORP_KIT=kit, DEBUG=debug), pytest.raises(error):
        call_command("shell", command=code)
    assert made == []


# --- system check ---


@pytest.mark.parametrize("deploy", [False, True])
@pytest.mark.parametrize("rule", sorted(RULES))
def test_check_refuses(rule: str, deploy: bool) -> None:
    kit, debug, _, check_id = RULES[rule]
    args = ["--deploy"] if deploy else []
    with (
        override_settings(SANDCORP_KIT=kit, DEBUG=debug),
        pytest.raises(SystemCheckError) as raised,
    ):
        call_command("check", *args, stdout=io.StringIO(), stderr=io.StringIO())
    assert check_id in str(raised.value) and "ai.provider" in str(raised.value)


@pytest.mark.parametrize("good", sorted(GOOD))
def test_check_passes(good: str) -> None:
    with override_settings(SANDCORP_KIT=GOOD[good]):
        call_command("check", stdout=io.StringIO(), stderr=io.StringIO())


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


# --- 시험 override ---


def test_override_outside_testing_refused() -> None:
    fake = FakeProvider()  # 시험 중에 만든다 — TESTING 밖 생성은 AdapterOutsideBoundary
    with (
        override_settings(SANDCORP_KIT={"TESTING": False, "ALLOW_FAKE": True}),
        pytest.raises(TestingOnly),
        llm_provider.override({"fake": fake}),
    ):
        pass


def test_override_real_in_demo_mode_refused() -> None:
    real = AnthropicProvider({}, account=AccountRef("ai.provider", "anthropic", "a", "a"))
    with (
        override_settings(SANDCORP_KIT={"DEMO_MODE": True}),
        pytest.raises(DemoModeViolation),
        llm_provider.override({"anthropic": real}),
    ):
        pass


def test_override_policy_rechecked_on_each_resolve() -> None:
    fake = FakeProvider()
    with llm_provider.override({"fake": fake}):
        assert llm_provider.resolve("fake") is fake
        with override_settings(SANDCORP_KIT={"TESTING": True, "DEMO_MODE": True, "SLOTS": {}}):
            assert llm_provider.resolve("fake") is fake
        real = AnthropicProvider({}, account=AccountRef("ai.provider", "anthropic", "a", "a"))
        with (
            llm_provider.override({"anthropic": real}),
            override_settings(SANDCORP_KIT={"TESTING": True, "DEMO_MODE": True}),
            pytest.raises(DemoModeViolation),
        ):
            llm_provider.resolve("anthropic")


# --- 경계 밖 생성(check_adapters 가 못 잡는 동적 경로) ---


@pytest.mark.parametrize("testing", [False, True])
def test_adapter_made_outside_boundary_refused_unless_testing(testing: bool) -> None:
    ref = AccountRef("ai.provider", "anthropic", "default", "default")
    made_by_name = getattr(
        importlib.import_module("sandcorp_kit.ai.providers"), "Anthropic" + "Provider"
    )
    with override_settings(SANDCORP_KIT={"TESTING": testing, **ai("anthropic")}):
        if testing:
            assert type(made_by_name({}, account=ref)) is AnthropicProvider
            return
        with pytest.raises(AdapterOutsideBoundary, match="AnthropicProvider"):
            made_by_name({}, account=ref)


@pytest.mark.parametrize("value", ["false", "0", "1", 1])
def test_policy_flags_take_only_booleans(value: object) -> None:
    """`bool("false")` 는 참이다 — 문자열·숫자 깃발은 fake 를 허용하지 않고 설정 오류로 막는다."""
    kit = {"TESTING": False, "ALLOW_FAKE": value, **ai("fake")}
    with (
        override_settings(SANDCORP_KIT=kit),
        pytest.raises(SlotMisconfigured, match=r"ALLOW_FAKE.. 는 True·False"),
    ):
        llm_provider.resolve("fake")
    with override_settings(SANDCORP_KIT=kit), pytest.raises(SystemCheckError, match="ALLOW_FAKE"):
        call_command("check", stdout=io.StringIO(), stderr=io.StringIO())
