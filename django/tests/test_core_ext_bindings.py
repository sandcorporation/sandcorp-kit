"""테넌트 바인딩·계정 고정의 입구마다 성공·거부(M0.1 「테넌트 바인딩」·「기록 해석」, X04).

다중 테넌트 두 학원(한빛·새싹)이 같은 자리 `notify.channel` 에 서로 다른 fake 계정을 쓴다.
입구: `bind()`·`kit_slots bind/unbind/accounts/unassigned/assign`·HTTP 밖 해석(문맥 없음)·
워커(첫 발송 고정·재시도·기록 계정 없음)·`kit_check`·웹훅 조회 범위.
"""

from __future__ import annotations

import io
import itertools
from collections.abc import Iterator
from datetime import timedelta
from typing import Any

import pytest
from django.core.management import CommandError, call_command
from django.http import HttpRequest, HttpResponse
from django.test import Client, override_settings
from django.urls import path

from sandcorp_kit.audit.models import AuditEvent
from sandcorp_kit.core import worker
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.errors import Rejected
from sandcorp_kit.core.ext import DemoModeViolation
from sandcorp_kit.core.ext.bindings import ACTION, bind, unbind
from sandcorp_kit.core.ext.errors import (
    AccountNotAllowed,
    BindingNotAllowed,
    InvalidBinding,
    SingleTenantBinding,
    SlotTenantRequired,
)
from sandcorp_kit.core.models import Outbox, SlotBinding, Tenant
from sandcorp_kit.core.signals import kit_ops_alert
from sandcorp_kit.notify import fake, service
from sandcorp_kit.notify.delivery import STATUS_TOPIC, schedule_status
from sandcorp_kit.notify.models import Message, Template, WebhookEndpoint
from sandcorp_kit.notify.slots import channel
from sandcorp_kit.notify.solapi import webhook_signature
from sandcorp_kit.notify.webhooks import register_endpoint
from tests.people import staff

FAKE_ALL = dict.fromkeys(("email", "sms", "lms", "alimtalk"), "fake")
SOLAPI = {"API_KEY": "k", "API_SECRET": "s", "PF_ID": "PF01", "SENDER": "0200000000"}
ACCOUNTS: dict[str, Any] = {  # Any: 설정
    "notify.channel": {
        "fake": {
            "hanbit": {"ID": "fake-hanbit", "TENANTS": ["hanbit"]},
            "hanbit2": {"ID": "fake-hanbit-2", "TENANTS": ["hanbit"]},
            "saessak": {"ID": "fake-saessak", "TENANTS": ["saessak"]},
        },
        "solapi": {
            "a": {"ID": "solapi-a", "TENANTS": ["hanbit"], "OPTIONS": SOLAPI},
            "b": {"ID": "solapi-b", "TENANTS": "*", "OPTIONS": SOLAPI},
        },
    }
}
KIT: dict[str, Any] = {  # Any: 설정
    "TENANCY": "multi",
    "SLOTS": {"notify.channel": FAKE_ALL},
    "ADAPTERS": ACCOUNTS,
}
SLOT = "notify.channel"


@pytest.fixture(autouse=True)
def _settings() -> Iterator[None]:
    with override_settings(SANDCORP_KIT=KIT):
        yield


@pytest.fixture
def hanbit(db: None) -> Tenant:
    return _academy("hanbit", "한빛")


@pytest.fixture
def saessak(db: None) -> Tenant:
    return _academy("saessak", "새싹")


def _academy(slug: str, name: str) -> Tenant:
    tenant = Tenant.objects.create(slug=slug, name=name)
    with with_tenant(tenant):
        Template(key="hello", channel="email", subject="안내", body="안녕하세요").save()
    return tenant


def _send(tenant: Tenant, who: str = "parent") -> Message:
    with with_tenant(tenant):
        return service.send("hello", to=f"{who}@{tenant.slug}.test")


def _journal(to: str) -> list[str]:
    return [j.account_id for j in fake.JOURNAL if to in str(j)]


# --- bind 와 해석 ---


def test_two_academies_send_with_their_own_accounts(hanbit: Tenant, saessak: Tenant) -> None:
    bind(hanbit, SLOT, "email", "fake", "hanbit")
    bind(saessak, SLOT, "email", "fake", "saessak")
    a, b = _send(hanbit), _send(saessak)
    assert worker.run_once("w").done == 2
    a.refresh_from_db()
    b.refresh_from_db()
    assert (a.adapter, a.account_id) == ("fake", "fake-hanbit")
    assert (b.adapter, b.account_id) == ("fake", "fake-saessak")
    assert _journal("hanbit.test")[-1:] == ["fake-hanbit"]
    assert _journal("saessak.test")[-1:] == ["fake-saessak"]
    changed = AuditEvent.objects.filter(action=ACTION).order_by("tenant_id")
    assert [e.meta["via"] for e in changed] == ["code", "code"]


def test_bind_other_tenants_account_is_refused(hanbit: Tenant, saessak: Tenant) -> None:
    with pytest.raises(AccountNotAllowed) as raised:
        bind(hanbit, SLOT, "email", "fake", "saessak")
    assert raised.value.status == 403
    assert not SlotBinding._base_manager.exists()  # check_tenancy: allow — 시험이 전부 본다
    denied = AuditEvent.objects.get(kind="security", action="core.slot.denied")
    assert denied.meta["entrance"] == "bind"


@pytest.mark.parametrize(
    ("adapter", "account", "fields"),
    [
        ("pigeon", "default", {"adapter": ["unknown_adapter"]}),
        ("fake", "nobody", {"account": ["unknown_account"]}),
    ],
)
def test_bind_bad_input_is_invalid_binding(
    hanbit: Tenant, adapter: str, account: str, fields: dict[str, list[str]]
) -> None:
    with pytest.raises(InvalidBinding) as raised:
        bind(hanbit, SLOT, "email", adapter, account)
    assert (raised.value.status, raised.value.fields) == (400, fields)


def test_demo_mode_refuses_bind_and_direct_row(hanbit: Tenant) -> None:
    demo = {**KIT, "DEMO_MODE": True}
    with override_settings(SANDCORP_KIT=demo):
        with pytest.raises(InvalidBinding) as raised:
            bind(hanbit, SLOT, "email", "smtp", "default")
        assert raised.value.fields == {"adapter": ["demo_mode_violation"]}
        with with_tenant(hanbit):
            SlotBinding(
                slot=SLOT, key="email", adapter="smtp", account="default", updated_at=now()
            ).save()
            with pytest.raises(DemoModeViolation):
                channel.resolve("email")
        with pytest.raises(CommandError):
            call_command("kit_check", stderr=io.StringIO())


def test_direct_row_with_other_tenants_account_is_refused(hanbit: Tenant, saessak: Tenant) -> None:
    with with_tenant(hanbit):
        SlotBinding(
            slot=SLOT, key="email", adapter="fake", account="saessak", updated_at=now()
        ).save()
        with pytest.raises(BindingNotAllowed):
            channel.resolve("email")
    err = io.StringIO()
    with pytest.raises(CommandError):
        call_command("kit_check", stderr=err)
    assert "kit_core.E152 notify.channel [hanbit]" in err.getvalue()


def test_per_tenant_slot_without_context_needs_a_tenant(db: None) -> None:
    with pytest.raises(SlotTenantRequired):
        channel.resolve("email")


def test_single_tenant_refuses_bind_and_kit_check_flags_rows(hanbit: Tenant) -> None:
    """단일 테넌트는 테넌트 바인딩을 읽지 않는다 — bind 는 효과 없는 성공 대신 설정 오류(종료 1)."""
    with override_settings(SANDCORP_KIT={**KIT, "TENANCY": "single"}):
        with pytest.raises(SingleTenantBinding):
            bind(hanbit, SLOT, "email", "fake", "hanbit")
        with pytest.raises(CommandError) as raised:
            _slots("bind", "hanbit", SLOT, "email", "fake", "--account", "hanbit")
        assert raised.value.returncode == 1
        assert "SingleTenantBinding" in str(raised.value)
        assert "단일 테넌트" in str(raised.value)
        assert not SlotBinding._base_manager.exists()  # check_tenancy: allow — 시험이 전부 본다
        with with_tenant(hanbit):  # 다중이던 때 저장한 행·DB 직접 행
            SlotBinding(
                slot=SLOT, key="email", adapter="fake", account="hanbit", updated_at=now()
            ).save()
        err = io.StringIO()
        with pytest.raises(CommandError):
            call_command("kit_check", stderr=err)
    assert "kit_core.E151 notify.channel [hanbit]" in err.getvalue()
    assert "단일 테넌트" in err.getvalue()


def test_unbind_falls_back_to_settings(hanbit: Tenant) -> None:
    bind(hanbit, SLOT, "email", "fake", "hanbit")
    assert unbind(hanbit, SLOT, "email") is True
    assert unbind(hanbit, SLOT, "email") is False
    with with_tenant(hanbit):
        assert channel.describe("email").source == "settings"


# --- 기록 해석(워커) ---


def test_retry_after_crash_keeps_the_pinned_account(hanbit: Tenant) -> None:
    """`sending` 저장 직후 워커가 죽고 바인딩이 바뀌어도 재시도는 고정한 옛 계정으로."""
    bind(hanbit, SLOT, "email", "fake", "hanbit")
    message = _send(hanbit)
    with with_tenant(hanbit):
        ref = channel.pin("email")
        Message.objects.filter(pk=message.pk).update(
            status="sending", adapter=ref.adapter, account_id=ref.id
        )
    bind(hanbit, SLOT, "email", "fake", "hanbit2")
    assert worker.run_once("w").done == 1
    message.refresh_from_db()
    assert (message.status, message.account_id) == (Message.Status.ACCEPTED, "fake-hanbit")
    assert _journal("hanbit.test")[-1:] == ["fake-hanbit"]


def test_recorded_account_gone_is_unknown_and_fails_kit_check(hanbit: Tenant) -> None:
    """같은 별칭을 다른 바깥 계정 ID 로 바꾸면 옛 기록은 다른 계정으로 대신하지 않는다."""
    message = _send(hanbit)
    with with_tenant(hanbit):
        Message.objects.filter(pk=message.pk).update(
            status="sending", adapter="fake", account_id="fake-old"
        )
    worker.run_once("w")
    message.refresh_from_db()
    assert message.status == Message.Status.UNKNOWN
    assert not [j for j in _journal("hanbit.test") if j == "fake-old"]
    err = io.StringIO()
    with pytest.raises(CommandError):
        call_command("kit_check", stderr=err)
    assert "kit_core.E151 notify.channel" in err.getvalue()
    assert "fake-old" in err.getvalue()


@pytest.fixture
def alerts() -> Iterator[list[str]]:
    seen: list[str] = []

    def receiver(sender: object, boundary: str, **_: object) -> None:
        seen.append(boundary)

    kit_ops_alert.connect(receiver, weak=False, dispatch_uid="bindings-alerts")
    yield seen
    kit_ops_alert.disconnect(dispatch_uid="bindings-alerts")


def _strand(message: Message, status: str = "sending") -> None:
    """계정 칸이 빈 옛 행(X04 마이그레이션이 정하지 못함) + 앞 워커가 죽은 Outbox 임대."""
    Message._base_manager.filter(pk=message.pk).update(  # check_tenancy: allow — 시험 준비
        status=status, adapter="", account_id="", provider_id=""
    )
    Outbox.objects.filter(topic="notify.send").update(
        status="sending", locked_until=now() - timedelta(minutes=1)
    )


def test_unpinned_old_row_is_not_resent_after_rebind(hanbit: Tenant, alerts: list[str]) -> None:
    """빈 옛 행은 지금 바인딩으로 재조회·재발송하지 않는다 — unknown·운영 알림(「기존 행」)."""
    bind(hanbit, SLOT, "email", "fake", "hanbit")
    message = _send(hanbit, "stranded")
    assert worker.run_once("w").done == 1
    _strand(message)
    bind(hanbit, SLOT, "email", "fake", "hanbit2")
    assert worker.run_once("w").unknown == 1
    message.refresh_from_db()
    assert (message.status, message.adapter, message.account_id) == ("unknown", "", "")
    assert _journal("stranded@") == ["fake-hanbit"]
    assert alerts == ["worker outbox:notify.send"]
    assert f"notify.message\thanbit\tnotify.channel\temail\t{message.pk}" in _slots("unassigned")


@pytest.mark.parametrize("status", ["queued", "sending"])
def test_unpinned_pending_rows_are_listed_as_unassigned(hanbit: Tenant, status: str) -> None:
    """빈 `sending`·시도한 적 있는 빈 `queued` 옛 행도 미배정 — 시도 전 새 행은 첫 발송이 고정."""
    message = _send(hanbit)
    assert str(message.pk) not in _slots("unassigned").splitlines()[-1]
    Message._base_manager.filter(pk=message.pk).update(  # check_tenancy: allow — 시험 준비
        status=status, attempts=1
    )
    assert f"notify.message\thanbit\tnotify.channel\temail\t{message.pk}" in _slots("unassigned")
    assert "1건" in _slots("assign", "hanbit", SLOT, "email", "fake", "--account", "hanbit")
    message.refresh_from_db()
    assert (message.adapter, message.account_id) == ("fake", "fake-hanbit")


def test_recorded_account_gone_on_status_lookup_alerts(hanbit: Tenant, alerts: list[str]) -> None:
    """상태 조회(`notify.status`)의 기록 계정 없음 — unknown 과 함께 운영 알림(send 경로와 같다)."""
    message = _send(hanbit)
    Message._base_manager.filter(pk=message.pk).update(  # check_tenancy: allow — 시험 준비
        status="accepted", adapter="fake", account_id="fake-old", provider_id="P1"
    )
    Outbox.objects.all().delete()
    with with_tenant(hanbit):
        message.refresh_from_db()
        schedule_status(message, 0)
    Outbox.objects.update(due_at=now())
    worker.run_once("w")
    message.refresh_from_db()
    assert message.status == Message.Status.UNKNOWN
    assert alerts == ["worker outbox:notify.status"]


def test_recorded_account_gone_on_lookup_alerts(hanbit: Tenant, alerts: list[str]) -> None:
    """재조회(lookup) 경로의 기록 계정 없음 — unknown 과 함께 운영 알림."""
    message = _send(hanbit)
    Message._base_manager.filter(pk=message.pk).update(  # check_tenancy: allow — 시험 준비
        status="sending", adapter="fake", account_id="fake-old"
    )
    Outbox.objects.update(status="sending", locked_until=now() - timedelta(minutes=1))
    assert worker.run_once("w").unknown == 1
    message.refresh_from_db()
    assert message.status == Message.Status.UNKNOWN
    assert alerts == ["worker outbox:notify.send"]


# --- 경계 ②(TENANTS 밖 계정)의 입구: HTTP·워커 첫 발송·기록 조회 ---


def _resolve_view(request: HttpRequest) -> HttpResponse:
    """요청 처리 중 해석 — 키트 HTTP 경계가 설정 오류를 500 `internal_error` 로."""
    found: Any = channel.resolve("email")  # Any: 어댑터 인스턴스의 계정
    return HttpResponse(found.account.id)


urlpatterns = [path("resolve", _resolve_view)]


def _foreign_binding(tenant: Tenant) -> None:
    """DB 복원·직접 수정으로 생긴 행 — 한빛에 새싹 전용 계정."""
    with with_tenant(tenant):
        SlotBinding(
            slot=SLOT, key="email", adapter="fake", account="saessak", updated_at=now()
        ).save()


def _denied(entrance: str) -> int:
    return AuditEvent.objects.filter(
        kind="security", action="core.slot.denied", meta__entrance=entrance
    ).count()


@pytest.mark.urls(__name__)
def test_http_resolve_outside_tenants_is_500(
    hanbit: Tenant, saessak: Tenant, alerts: list[str]
) -> None:
    client = staff(hanbit, "manager", "admin")
    bind(hanbit, SLOT, "email", "fake", "hanbit")
    ok = client.get("/resolve", headers={"X-Tenant": "hanbit"})
    assert (ok.status_code, ok.content) == (200, b"fake-hanbit")
    SlotBinding._base_manager.all().delete()  # check_tenancy: allow — 시험 준비
    _foreign_binding(hanbit)
    client.raise_request_exception = False
    response = client.get("/resolve", headers={"X-Tenant": "hanbit"})
    assert response.status_code == 500
    assert response.json()["error"] == "internal_error"
    assert alerts == ["http"]
    assert _denied("resolve") == 1


def test_worker_first_send_outside_tenants_fails_dead(
    hanbit: Tenant, saessak: Tenant, alerts: list[str]
) -> None:
    _foreign_binding(hanbit)
    message = _send(hanbit, "foreign")
    assert worker.run_once("w").dead == 1
    message.refresh_from_db()
    assert (message.status, message.adapter) == (Message.Status.FAILED, "")
    assert "BindingNotAllowed" in message.error
    assert Outbox.objects.get().status == Outbox.Status.DEAD
    assert _journal("foreign@") == []
    assert alerts == ["worker outbox:notify.send"]
    assert _denied("resolve") == 1


def test_worker_retry_of_record_outside_tenants_fails_dead(
    hanbit: Tenant, saessak: Tenant, alerts: list[str]
) -> None:
    """기록 해석(재시도) — 고정된 계정이 그 테넌트에 허용되지 않으면 보내지 않는다."""
    message = _send(hanbit, "restored")
    Message._base_manager.filter(pk=message.pk).update(  # check_tenancy: allow — DB 복원 행
        attempts=1, adapter="fake", account_id="fake-saessak"
    )
    assert worker.run_once("w").dead == 1
    message.refresh_from_db()
    assert (message.status, message.account_id) == (Message.Status.FAILED, "fake-saessak")
    assert "BindingNotAllowed" in message.error
    assert _journal("restored@") == []
    assert alerts == ["worker outbox:notify.send"]
    assert _denied("recorded") == 1


def test_worker_lookup_of_record_outside_tenants_is_unknown(
    hanbit: Tenant, saessak: Tenant, alerts: list[str]
) -> None:
    """기록 해석(재조회) — 보냈는지 모르니 failed·대체가 아니라 unknown·운영 알림·보안 기록."""
    message = _send(hanbit, "restored")
    Message._base_manager.filter(pk=message.pk).update(  # check_tenancy: allow — DB 복원 행
        status="sending", attempts=1, adapter="fake", account_id="fake-saessak"
    )
    Outbox.objects.update(status="sending", locked_until=now() - timedelta(minutes=1))
    assert worker.run_once("w").unknown == 1
    message.refresh_from_db()
    assert message.status == Message.Status.UNKNOWN
    assert "BindingNotAllowed" in message.error
    assert _journal("restored@") == []
    assert alerts == ["worker outbox:notify.send"]
    assert _denied("recorded") == 1


def test_status_lookup_of_record_outside_tenants_is_unknown(
    hanbit: Tenant, saessak: Tenant, alerts: list[str]
) -> None:
    message = _send(hanbit)
    Message._base_manager.filter(pk=message.pk).update(  # check_tenancy: allow — DB 복원 행
        status="accepted", adapter="fake", account_id="fake-saessak", provider_id="P1"
    )
    Outbox.objects.all().delete()
    with with_tenant(hanbit):
        message.refresh_from_db()
        schedule_status(message, 0)
    Outbox.objects.update(due_at=now())
    worker.run_once("w")
    message.refresh_from_db()
    assert message.status == Message.Status.UNKNOWN
    assert alerts == ["worker outbox:notify.status"]
    assert _denied("recorded") == 1


# --- 관리 명령 ---


def _slots(*args: str) -> str:
    out = io.StringIO()
    call_command("kit_slots", *args, stdout=out)
    return out.getvalue()


def test_kit_slots_bind_accounts_unbind(hanbit: Tenant) -> None:
    assert "→ fake/hanbit" in _slots("bind", "hanbit", SLOT, "email", "fake", "--account", "hanbit")
    _send(hanbit)
    worker.run_once("w")
    accounts = _slots("accounts")
    assert "notify.channel\tfake\tfake-hanbit\thanbit\thanbit\tnotify.message\t1" in accounts
    assert "지움" in _slots("unbind", "hanbit", SLOT, "email")
    assert AuditEvent.objects.filter(action=ACTION, meta__via="kit_slots").count() == 2


def test_kit_slots_bind_refusals_exit_1(hanbit: Tenant, saessak: Tenant) -> None:
    for args in (
        ("bind", "hanbit", SLOT, "email", "fake", "--account", "saessak"),
        ("bind", "hanbit", SLOT, "email", "pigeon", "--account", "default"),
        ("bind", "nobody", SLOT, "email", "fake", "--account", "hanbit"),
        ("bind", "hanbit", SLOT, "email", "fake"),
    ):
        with pytest.raises(CommandError) as raised:
            _slots(*args)
        assert raised.value.returncode == 1
    assert not SlotBinding._base_manager.exists()  # check_tenancy: allow — 시험이 전부 본다


def test_kit_slots_unassigned_and_assign(hanbit: Tenant, saessak: Tenant) -> None:
    """마이그레이션이 비워 둔 옛 행 → unassigned 에 보이고 assign 으로 정한다(② 검사)."""
    message = _send(hanbit)
    with with_tenant(hanbit):
        Message.objects.filter(pk=message.pk).update(status="unknown")
    assert f"notify.message\thanbit\tnotify.channel\temail\t{message.pk}" in _slots("unassigned")
    with pytest.raises(CommandError):
        _slots("assign", "hanbit", SLOT, "email", "fake", "--account", "saessak")
    assert "1건" in _slots("assign", "hanbit", SLOT, "email", "fake", "--account", "hanbit")
    message.refresh_from_db()
    assert (message.adapter, message.account_id) == ("fake", "fake-hanbit")
    assert str(message.pk) not in _slots("unassigned")


# --- 웹훅 조회 범위 ---


def _hook(endpoint: WebhookEndpoint, *ids: str) -> int:
    body = ("[" + ",".join(f'{{"messageId": "{i}"}}' for i in ids) + "]").encode()
    t = str(int(now().timestamp()))
    signature = f"t={t},v1={webhook_signature(endpoint.secret, t, body)}"
    response = Client().post(
        f"/kit/notify/webhooks/solapi/{endpoint.pk}/",
        body,
        content_type="application/json",
        headers={"X-Solapi-Signature": signature},
    )
    return response.status_code


_SEQ = itertools.count()


def _accepted(tenant: Tenant, account_id: str, provider_id: str) -> Message:
    message = _send(tenant, f"p{next(_SEQ)}")
    with with_tenant(tenant):
        Message.objects.filter(pk=message.pk).update(
            status="accepted", adapter="solapi", account_id=account_id, provider_id=provider_id
        )
    return message


def _looked_up() -> list[str]:
    rows = Outbox.objects.filter(topic=STATUS_TOPIC, idempotency_key__startswith="webhook:")
    return sorted(str(r.payload["message_id"]) for r in rows)


def test_webhook_finds_only_its_own_accounts_messages(hanbit: Tenant, saessak: Tenant) -> None:
    """같은 테넌트 두 계정의 겹친 provider_id → 자기 기록만, 옛 엔드포인트 → 옛 계정, 중복 → 1번."""
    old = _accepted(hanbit, "solapi-a", "P1")
    new = _accepted(hanbit, "solapi-b", "P1")
    with with_tenant(hanbit):
        old_hook = WebhookEndpoint.objects.create(
            tenant=hanbit, provider="solapi", adapter="solapi", account_id="solapi-a", secret="x"
        )
    assert _hook(old_hook, "P1") == 200
    assert _hook(old_hook, "P1") == 200
    assert _looked_up() == [str(old.pk)]
    assert str(new.pk) not in _looked_up()


def test_webhook_ignores_other_tenants_message_id(hanbit: Tenant, saessak: Tenant) -> None:
    _accepted(saessak, "solapi-b", "P9")
    hook = WebhookEndpoint.objects.create(
        tenant=hanbit, provider="solapi", adapter="solapi", account_id="solapi-b", secret="x"
    )
    assert _hook(hook, "P9") == 200
    assert _looked_up() == []
    assert AuditEvent.objects.filter(kind="security", meta__reason="unknown_message").count() == 1


def test_provider_id_is_unique_per_account_but_blanks_do_not_collide(hanbit: Tenant) -> None:
    """유일 (테넌트, 어댑터, 계정 ID, provider_id) — 빈 값끼리는 걸리지 않는다."""
    from django.db import IntegrityError, transaction

    _accepted(hanbit, "solapi-a", "")
    _accepted(hanbit, "", "P5")
    _accepted(hanbit, "", "P5")
    _accepted(hanbit, "solapi-a", "P5")
    _accepted(hanbit, "solapi-b", "P5")
    with pytest.raises(IntegrityError), transaction.atomic():
        _accepted(hanbit, "solapi-a", "P5")


# --- 웹훅 주소 등록: 바인딩 없이 설정 계정 하나로 정할 때도 ② ---


def test_register_endpoint_fallback_account_checks_tenants(hanbit: Tenant, saessak: Tenant) -> None:
    only_hanbit = {"a": {"ID": "solapi-a", "TENANTS": ["hanbit"], "OPTIONS": SOLAPI}}
    kit = {**KIT, "ADAPTERS": {SLOT: {**ACCOUNTS[SLOT], "solapi": only_hanbit}}}
    with override_settings(SANDCORP_KIT=kit):
        with with_tenant(hanbit):
            assert register_endpoint().account_id == "solapi-a"
        with with_tenant(saessak), pytest.raises(Rejected) as raised:
            register_endpoint()
    assert raised.value.fields == {"adapter": ["invalid_binding"]}
    assert "TENANTS" in str(raised.value) or "테넌트" in str(raised.value)
    assert WebhookEndpoint.objects.filter(tenant=saessak).count() == 0
