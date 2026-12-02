"""알림 받는이 번호(M0.2 ⑥ 입구 표 「알림」·Y10) — 정규 별칭·채널 정책·대체 발송·이전·목록 필터."""

from __future__ import annotations

import importlib
import logging
import threading
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from typing import Any, cast

import pytest
from django.db import connection
from django.db.migrations.loader import MigrationLoader
from django.test import override_settings

from sandcorp_kit.core import phone, worker
from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.errors import InvalidFilter, Rejected
from sandcorp_kit.core.listing import ListPage, ListSpec
from sandcorp_kit.core.models import Tenant
from sandcorp_kit.core.principal import Principal
from sandcorp_kit.notify import service, slots
from sandcorp_kit.notify.fake import FakeChannel
from sandcorp_kit.notify.models import Message, Template
from sandcorp_kit.notify.solapi import message_body
from tests.kit_testapp.models import Contact

START = datetime(2026, 3, 2, 1, 0, tzinfo=UTC)  # 10:00 KST
NOBODY = Principal(iss="kit:test", sub="1", kind="user", via="api")
KIT: dict[str, Any] = {"TENANCY": "multi", "NOTIFY": {"SENDER": "0200000000"}}  # Any: 설정


@pytest.fixture
def clock() -> Iterator[None]:
    with use_clock(FixedClock(START)):
        yield


def _templates() -> None:
    Template(key="info", channel="sms", body="수업 안내").save()
    Template(
        key="talk",
        channel="alimtalk",
        body="수업 안내",
        kakao_template_code="KA01TP0001",
        kakao_status="approved",
        fallback_template="수업",
    ).save()


@pytest.fixture
def tenant(db: None, clock: None) -> Iterator[Tenant]:
    hanbit = Tenant.objects.create(slug="hanbit", name="한빛")
    with override_settings(SANDCORP_KIT=KIT), with_tenant(hanbit):
        _templates()
        yield hanbit


# --- 정규 별칭 ---


@pytest.mark.parametrize(
    ("first", "again"),
    [("010-0000-0001", "+821000000001"), ("+821000000001", "010-0000-0001")],
)
def test_reshaped_retry_finds_same_row(tenant: Tenant, first: str, again: str) -> None:
    one = service.send("info", to=first)
    assert service.send("info", to=again).pk == one.pk
    assert service.send("info", to="01000000001").pk == one.pk
    assert Message.objects.count() == 1
    assert (one.idempotency_key, one.default_alias) == ("info|+821000000001|",) * 2


def test_explicit_key_has_no_alias(tenant: Tenant) -> None:
    message = service.send("info", to="010-0000-0001", idempotency_key="k1")
    assert (message.idempotency_key, message.default_alias) == ("k1", None)


def test_old_row_key_stays_and_alias_catches_retry(tenant: Tenant) -> None:
    """옛 행(원문 키·이전이 채운 별칭) — 키는 그대로, 새 모양 재요청은 별칭으로 그 행."""
    old = service.send("info", to="010-0000-0001")
    Message.objects.filter(pk=old.pk).update(
        recipient="010-0000-0001", idempotency_key="info|010-0000-0001|"
    )
    assert service.send("info", to="+82 10 0000 0001").pk == old.pk
    old.refresh_from_db()
    assert old.idempotency_key == "info|010-0000-0001|"


# --- 채널 정책 ---


@pytest.mark.parametrize(
    ("to", "policy", "kind"),
    [
        ("011-000-0001", {}, "mobile_legacy"),
        ("1588-1234", {"*": ["representative"], "sms": ["mobile"]}, "representative"),
        ("0505-123-4567", {"lms": ["safe"]}, "safe"),
    ],
)
def test_channel_policy_rejects_before_write(
    tenant: Tenant, to: str, policy: dict[str, list[str]], kind: str
) -> None:
    with (
        override_settings(
            SANDCORP_KIT={**KIT, "NOTIFY": {**KIT["NOTIFY"], "ACCEPT_KINDS": policy}}
        ),
        pytest.raises(phone.InvalidPhone) as caught,
    ):
        service.send("info", to=to)
    assert (caught.value.code, caught.value.extra) == (
        "invalid_phone",
        {"reason": "not_mobile", "kind": kind},
    )
    assert Message.objects.count() == 0


def test_queue_message_entrance_parses_and_checks_policy(tenant: Tenant) -> None:
    template = Template.objects.get(key="info")

    def queue(to: str) -> Message:
        message = Message(
            recipient=to, channel="sms", template=template, body="b", idempotency_key=to
        )
        return service.queue_message(message, START)

    assert queue("010-0000-0001").recipient == "+821000000001"
    for bad in ("010-000-0001", "011-000-0001"):
        with pytest.raises(phone.InvalidPhone):
            queue(bad)
    assert Message.objects.count() == 1


# --- 발송 ---


def _run(channel: FakeChannel) -> None:
    with slots.channel.override({"alimtalk": channel, "sms": channel, "lms": channel}):
        worker.run_once("w1")


def test_provider_gets_national(tenant: Tenant) -> None:
    message = service.send("info", to="+82 10-0000-0001")
    assert message_body(message, sender="0200000000", pf_id="PF01")["to"] == "01000000001"
    fake = FakeChannel()
    _run(fake)
    assert [s.recipient for s in fake.sent] == ["01000000001"]


def test_old_waiting_row_fails_invalid_phone_without_fallback(tenant: Tenant) -> None:
    message = service.send("talk", to="010-0000-0001")
    Message.objects.filter(pk=message.pk).update(recipient="010-0000-0001 010-0000-0002")
    fake = FakeChannel()
    _run(fake)
    message.refresh_from_db()
    assert (message.status, message.error, fake.sent) == ("failed", "invalid_phone", [])
    assert Message.objects.filter(fallback_of=message).count() == 0


def test_fallback_rechecks_new_channel_policy(
    tenant: Tenant, caplog: pytest.LogCaptureFixture
) -> None:
    policy = {"alimtalk": ["mobile", "mobile_legacy"]}  # 문자 채널은 기본(mobile)
    with override_settings(
        SANDCORP_KIT={**KIT, "NOTIFY": {**KIT["NOTIFY"], "ACCEPT_KINDS": policy}}
    ):
        message = service.send("talk", to="011-000-0001")
        fake = FakeChannel(fail=[Rejected("없는 번호")])
        with caplog.at_level(logging.WARNING, "sandcorp_kit.ops"):
            _run(fake)
    message.refresh_from_db()
    assert message.status == "failed"
    assert Message.objects.filter(fallback_of=message).count() == 0
    assert "정책 거부" in caplog.text


def test_fallback_keeps_canonical(tenant: Tenant) -> None:
    message = service.send("talk", to="010-0000-0001")
    _run(FakeChannel(fail=[Rejected("없는 번호")]))
    fallback = Message.objects.get(fallback_of=message)
    assert (fallback.channel, fallback.recipient) == ("sms", "+821000000001")


# --- 이전(0003) ---


def _fill_alias() -> None:
    """0003 의 RunPython 을 그 시점 역사 모델로 다시 돌린다 — 0004(OptOut 병합)가 비가역이라
    0002 로 되돌려 다시 올리지 못한다. 0003 이 더한 칸·제약은 지금 표에 그대로 있다."""
    name = "0003_message_default_alias"
    state = MigrationLoader(connection).project_state(("kit_notify", name))
    module = importlib.import_module(f"sandcorp_kit.notify.migrations.{name}")
    module.fill_alias(state.apps, None)


@pytest.mark.django_db
def test_migration_fills_alias_and_moves_waiting_recipients(clock: None) -> None:
    hanbit = Tenant.objects.create(slug="hanbit", name="한빛")
    with override_settings(SANDCORP_KIT=KIT), with_tenant(hanbit):
        _templates()
        rows = {}
        for name, to, status in [
            ("hyphen", "010-0000-0001", "queued"),
            ("digits", "01000000001", "delivered"),  # 같은 번호 다른 모양 — 이미 중복 발송
            ("bad", "010-0000-0002, 010-0000-0003", "queued"),
            ("done", "010-0000-0004", "delivered"),
        ]:
            message = service.send("info", to="010-0000-0009", idempotency_key=name)
            Message.objects.filter(pk=message.pk).update(
                recipient=to, idempotency_key=f"info|{to}|", default_alias=None, status=status
            )
            rows[name] = message.pk
        service.send("info", to="010-0000-0008", idempotency_key="direct")
    _fill_alias()
    got = {
        name: Message._base_manager.values_list(
            "recipient", "idempotency_key", "default_alias"
        ).get(pk=pk)
        for name, pk in rows.items()
    }
    assert got == {
        "hyphen": ("+821000000001", "info|010-0000-0001|", "info|+821000000001|"),
        "digits": ("01000000001", "info|01000000001|", None),
        "bad": ("010-0000-0002, 010-0000-0003", "info|010-0000-0002, 010-0000-0003|", None),
        "done": ("010-0000-0004", "info|010-0000-0004|", "info|+821000000004|"),
    }
    direct = Message._base_manager.get(idempotency_key="direct")
    assert direct.default_alias is None


# --- 같은 번호 두 모양 동시 요청 ---


@pytest.mark.django_db(transaction=True)
def test_two_shapes_at_once_make_one_row(clock: None) -> None:
    if connection.vendor == "sqlite":
        pytest.skip("SQLite 대체 금지 — PostgreSQL·MySQL 칸에서 돈다")
    hanbit = Tenant.objects.create(slug="hanbit", name="한빛")
    with override_settings(SANDCORP_KIT=KIT), with_tenant(hanbit):
        _templates()
    barrier = threading.Barrier(2)
    found: list[int] = []

    def request(to: str) -> Callable[[], None]:
        def run() -> None:
            try:
                with override_settings(SANDCORP_KIT=KIT), with_tenant(hanbit):
                    barrier.wait(5)
                    found.append(service.send("info", to=to).pk)
            finally:
                connection.close()

        return run

    threads = [threading.Thread(target=request(to)) for to in ("010-0000-0001", "+821000000001")]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(10)
    assert len(found) == 2 and found[0] == found[1]
    assert Message._base_manager.filter(tenant=hanbit).count() == 1


# --- 목록 필터·마스킹 ---


SPEC = ListSpec(Contact, fields=["name", "phone"], filters={"phone": ["exact", "in"]})


@pytest.mark.django_db
def test_list_filter_compares_canonical() -> None:
    Contact.objects.create(name="a", phone="010-0000-0001")
    Contact.objects.create(name="b", phone="010-0000-0002")
    with with_tenant(Tenant.objects.create(slug="hanbit", name="한빛")):  # 접속기록이 테넌트를 쓴다
        one = cast(ListPage, SPEC.run(NOBODY, {"filter[phone]": "01000000001"}))
        both = cast(
            ListPage, SPEC.run(NOBODY, {"filter[phone__in]": "+821000000001,010 0000 0002"})
        )
    assert [i["name"] for i in one["items"]] == ["a"]
    assert sorted(str(i["name"]) for i in both["items"]) == ["a", "b"]


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("param", "value"),
    [("filter[phone]", "010-000-0001"), ("filter[phone__in]", "01000000001,010-0000-0001, 0")],
)
def test_list_filter_rejects_any_bad_value(param: str, value: str) -> None:
    with pytest.raises(InvalidFilter) as caught:
        SPEC.run(NOBODY, {param: value})
    assert caught.value.extra.get("fields", caught.value.fields) == {param: ["invalid_filter"]}


@pytest.mark.parametrize(
    ("value", "masked"),
    [
        ("010-1234-5678", "010-****-5678"),
        ("+821012345678", "010-****-5678"),
        ("옛 값 5678", "****5678"),
    ],
)
def test_mask_rule(value: str, masked: str) -> None:
    assert phone.mask(value) == masked
