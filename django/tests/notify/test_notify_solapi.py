"""SMS·알림톡 — 솔라피 어댑터(가짜 HTTP + 문서 예시 고정본)·정책·대체 발송·상태 조회·웹훅."""

from __future__ import annotations

import json
import logging
from collections.abc import Iterator, Mapping
from dataclasses import astuple
from datetime import UTC, datetime, timedelta

import pytest
from django.test import Client, override_settings

from sandcorp_kit.audit.models import AuditEvent
from sandcorp_kit.core import worker
from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.errors import InvalidArgs, KitConfigError, NeedsHuman, NotFound, Rejected
from sandcorp_kit.core.models import Outbox, Tenant
from sandcorp_kit.notify import service, slots
from sandcorp_kit.notify import solapi as solapi_module
from sandcorp_kit.notify.channels import Delivery
from sandcorp_kit.notify.checks import check_sender
from sandcorp_kit.notify.fake import FakeChannel
from sandcorp_kit.notify.models import Message, OptOut, Template
from sandcorp_kit.notify.solapi import SolapiChannel
from sandcorp_kit.notify.webhooks import register_endpoint
from tests import event_compat
from tests.channels import adapters, solapi_channel
from tests.fake_http import Answer, FakeHttp, Step
from tests.vectors import VECTORS, Case, cases, load

START = datetime(2026, 3, 2, 1, 0, tzinfo=UTC)  # 서울 10시
RECORDED = VECTORS / "notify" / "recorded" / "solapi"
NOTIFY = {
    "TENANCY": "multi",
    "NOTIFY": {"AD_OPT_OUT": "무료수신거부 0800000000"},
    "ADAPTERS": adapters(),
}


SEND = "https://api.solapi.com/messages/v4/send-many/detail"
LIST = "https://api.solapi.com/messages/v4/list"
PROVIDER_ID = "M4V20260302090000ABCDEFGHIJKLMNO"


def solapi(http: FakeHttp) -> SolapiChannel:
    """설정의 솔라피 계정으로 — 전송기만 `http` 의 가짜 네트워크로."""
    return solapi_channel(http.network)


def fake_solapi(answers: list[Step], *, dns: Mapping[str, list[str]] | None = None) -> FakeHttp:
    http = FakeHttp(answers, dns=dns)
    if dns:
        for url in (SEND, LIST):
            http.net.route(url, http._answer)
        return http
    return http.serve(SEND, LIST)


def recorded(name: str, status: int = 200) -> Answer:
    return Answer(status, (RECORDED / name).read_bytes())


@pytest.fixture(autouse=True)
def _settings() -> Iterator[None]:
    with override_settings(SANDCORP_KIT=NOTIFY):
        yield


@pytest.fixture
def clock() -> Iterator[FixedClock]:
    with use_clock(FixedClock(START)) as value:
        assert isinstance(value, FixedClock)
        yield value


@pytest.fixture
def tenant(db: None) -> Iterator[Tenant]:
    tenant = Tenant.objects.create(slug="hanbit", name="한빛")
    with with_tenant(tenant):
        Template(
            key="remind",
            channel="alimtalk",
            body="#{student} 님, 내일 #{course} 수업이 있습니다",
            kakao_template_code="KA01TP0001",
            kakao_status="approved",
            fallback_template="#{student} 님, 내일 수업이 있습니다",
        ).save()
        Template(key="text", channel="sms", body="#{body}").save()
        Template(key="promo", channel="sms", body="#{body}", purpose="ad").save()
        yield tenant


@pytest.fixture
def fake() -> Iterator[FakeChannel]:
    channel = FakeChannel()
    with slots.channel.override({"alimtalk": channel, "sms": channel, "lms": channel}):
        yield channel


def _remind(**kwargs: object) -> Message:
    return service.send(
        "remind",
        to="01000000001",
        vars={"student": "가상 학생", "course": "수학"},
        **kwargs,  # type: ignore[arg-type]
    )


# --- 어댑터(가짜 HTTP) ---


def test_alimtalk_request_disables_solapi_fallback(tenant: Tenant, clock: FixedClock) -> None:
    http = fake_solapi([recorded("send-many-detail.json")])
    message = _remind()
    with slots.channel.override({"alimtalk": solapi(http)}):
        assert worker.run_once("w").done == 1
    method, url, headers, body = astuple(http.requests[0])
    assert (method, url) == ("POST", "https://api.solapi.com/messages/v4/send-many/detail")
    assert headers["Authorization"].startswith("HMAC-SHA256 apiKey=k, date=2026-03-02T01:00:00Z")
    sent = json.loads(body or b"")["messages"][0]
    assert sent["type"] == "ATA" and sent["from"] == "0200000000"
    assert sent["kakaoOptions"] == {
        "pfId": "PF01",
        "templateId": "KA01TP0001",
        "variables": {"#{student}": "가상 학생", "#{course}": "수학"},
        "disableSms": True,
    }
    message.refresh_from_db()
    assert (message.status, message.provider_id) == ("accepted", "M4V20260302090000ABCDEFGHIJKLMNO")


@pytest.mark.parametrize(
    ("reply", "tally", "status"),
    [
        (lambda: recorded("send-many-detail-failed.json"), "dead", "failed"),
        (lambda: Answer(503), "retried", "queued"),
        (lambda: "connect", "retried", "queued"),
        (lambda: "body", "unknown", "unknown"),
    ],
)
def test_solapi_send_errors(
    tenant: Tenant, clock: FixedClock, reply: object, tally: str, status: str
) -> None:
    http = fake_solapi([reply()])  # type: ignore[operator]
    message = service.send("text", to="01000000001", vars={"body": "안녕"})
    with slots.channel.override({"sms": solapi(http)}):
        assert getattr(worker.run_once("w"), tally) == 1
    message.refresh_from_db()
    assert message.status == status


@pytest.mark.parametrize(
    ("code", "result"), [("4000", "delivered"), ("3000", "pending"), ("3107", "failed")]
)
def test_solapi_status(code: str, result: str, clock: FixedClock) -> None:
    data = json.loads((RECORDED / "list.json").read_bytes())
    data["messageList"]["M4V20260302090000ABCDEFGHIJKLMNO"]["statusCode"] = code
    http = fake_solapi([Answer(200, json.dumps(data).encode())])
    assert solapi(http).status(PROVIDER_ID) == result
    assert http.requests[0].url == f"{LIST}?messageId={PROVIDER_ID}"


@pytest.mark.parametrize("op", ["send", "status"])
def test_solapi_private_address_makes_no_connection(
    tenant: Tenant, clock: FixedClock, op: str
) -> None:
    """C5 — 이름이 사설 주소로 풀리면 연결 0. 설정 잘못이라 재시도·대체 없이 실패."""
    http = fake_solapi([recorded("send-many-detail.json")], dns={"api.solapi.com": ["10.0.0.9"]})
    if op == "status":
        with pytest.raises(KitConfigError):
            solapi(http).status(PROVIDER_ID)
    else:
        message = service.send("text", to="01000000001", vars={"body": "안녕"})
        with slots.channel.override({"sms": solapi(http)}):
            assert worker.run_once("w").dead == 1
        message.refresh_from_db()
        assert message.status == "failed"
    assert (http.requests, http.net.calls) == ([], [])


def test_solapi_signs_each_request_once_and_only_its_endpoints(
    clock: FixedClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    signed: list[str] = []
    real = solapi_module.auth_header

    def counting(*args: str) -> str:
        signed.append(args[3])
        return real(*args)

    monkeypatch.setattr(solapi_module, "auth_header", counting)
    other = "https://api.solapi.com/messages/v4/other"
    http = fake_solapi([recorded("list.json"), Answer(200, b"{}")])
    http.serve(other)
    channel = solapi(http)
    channel.status(PROVIDER_ID)
    channel.transport.fetch(other)  # type: ignore[union-attr]
    first, second = http.requests
    assert first.headers["Authorization"].startswith("HMAC-SHA256 apiKey=k, ")
    assert "Authorization" not in second.headers
    assert len(signed) == 1


def test_status_lookup_failure_keeps_message_accepted(tenant: Tenant, clock: FixedClock) -> None:
    """상태 조회가 끊기면 메시지 상태는 그대로 — 다음 조회에서 다시 본다."""
    http = fake_solapi([recorded("send-many-detail.json"), "body", "connect"])
    message = service.send("text", to="01000000001", vars={"body": "안녕"})
    with slots.channel.override({"sms": solapi(http)}):
        assert worker.run_once("w").done == 1
        for _ in range(2):
            clock.advance(600)
            worker.run_once("w")
    message.refresh_from_db()
    assert message.status == "accepted"
    assert len(http.requests) == 2  # 보내기 1 + 끊긴 조회 1(연결 실패는 바이트 0)


def test_sms_or_lms_by_euckr_bytes(tenant: Tenant, fake: FakeChannel) -> None:
    assert service.send("text", to="010-0000-0010", vars={"body": "가" * 45}).channel == "sms"
    assert service.send("text", to="010-0000-0011", vars={"body": "가" * 46}).channel == "lms"
    with pytest.raises(InvalidArgs) as error:
        service.send("text", to="010-0000-0012", vars={"body": "안녕 😀"})
    assert (error.value.code, error.value.extra["position"]) == ("unencodable_char", "3")


# --- 정책 ---


def test_alimtalk_ad_template_is_refused(tenant: Tenant) -> None:
    with pytest.raises(InvalidArgs) as error:
        Template(key="ad", channel="alimtalk", body="할인", purpose="ad").save()
    assert error.value.fields == {"purpose": ["alimtalk_ad"]}


def test_unapproved_alimtalk_is_refused(tenant: Tenant) -> None:
    Template.objects.filter(key="remind").update(kakao_status="pending")
    with pytest.raises(InvalidArgs) as error:
        _remind()
    assert error.value.fields == {"template": ["not_approved"]}


def test_ad_policy(tenant: Tenant, fake: FakeChannel, clock: FixedClock) -> None:
    def promo(**kwargs: object) -> Message:
        return service.send("promo", to="01000000009", vars={"body": "봄 할인"}, **kwargs)  # type: ignore[arg-type]

    with pytest.raises(InvalidArgs) as error:
        promo()
    assert error.value.fields == {"consent": ["required"]}
    night = datetime(2026, 3, 2, 12, 30, tzinfo=UTC)  # 서울 21:30
    with pytest.raises(InvalidArgs) as error:
        promo(consent=True, due_at=night)
    assert error.value.fields == {"due_at": ["ad_night"]}
    message = promo(consent=True)
    assert message.body == "(광고)봄 할인\n무료수신거부 0800000000"
    OptOut(recipient="01000000008").save()
    with pytest.raises(InvalidArgs) as error:
        service.send("promo", to="01000000008", vars={"body": "x"}, consent=True)
    assert error.value.fields == {"to": ["opted_out"]}


def test_sender_is_required_for_text_channels() -> None:
    with override_settings(SANDCORP_KIT={"ADAPTERS": adapters({"API_KEY": "k"})}):
        assert "kit_notify.E001" in [m.id for m in check_sender(None)]
    assert "kit_notify.E001" not in [m.id for m in check_sender(None)]


# --- 대체 발송·상태 조회 ---


def test_alimtalk_failure_falls_back_to_sms_once(
    tenant: Tenant, fake: FakeChannel, clock: FixedClock
) -> None:
    message = _remind()
    worker.run_once("w")
    fake.results["fake-1"] = Delivery.FAILED
    clock.advance(600)
    worker.run_once("w")  # 10분 뒤 조회 → 실패 → 대체 SMS 쌓임
    worker.run_once("w")
    message.refresh_from_db()
    fallback = Message.objects.get(fallback_of=message)
    assert (message.status, fallback.channel, fallback.status) == ("failed", "sms", "accepted")
    assert [s.channel for s in fake.sent] == ["alimtalk", "sms"]
    assert fake.sent[1].body == "가상 학생 님, 내일 수업이 있습니다"
    clock.advance(86400 * 2)
    worker.run_once("w")
    assert Message.objects.filter(fallback_of__isnull=False).count() == 1


@pytest.mark.parametrize(
    ("error", "status", "outbox", "fallbacks"),
    [
        (NeedsHuman("응답 없음"), "unknown", "unknown", 0),  # 보냈는지 모름 — 대체 발송 금지
        (KitConfigError("키 없음"), "failed", "dead", 0),  # C2 — 설정 오류, 대체 발송 금지
        (Rejected("없는 번호"), "failed", "dead", 1),  # 최종 실패 — 대체 발송
        (NotFound("없는 템플릿"), "failed", "dead", 1),  # C1 — 곧바로 최종 실패
    ],
)
def test_alimtalk_send_error_settles_message_and_fallback(
    tenant: Tenant,
    fake: FakeChannel,
    clock: FixedClock,
    error: Exception,
    status: str,
    outbox: str,
    fallbacks: int,
) -> None:
    fake.fail.append(error)
    message = _remind()
    worker.run_once("w")
    clock.advance(86400)
    worker.run_once("w")
    message.refresh_from_db()
    row = Outbox.objects.get(topic="notify.send", idempotency_key=f"message:{message.pk}")
    assert (message.status, row.status, row.attempts) == (status, outbox, 1)
    assert Message.objects.filter(fallback_of=message).count() == fallbacks


def test_accepted_then_delivered_by_polling_without_jobs(
    tenant: Tenant, fake: FakeChannel, clock: FixedClock
) -> None:
    message = _remind()
    worker.run_once("w")
    clock.advance(600)
    worker.run_once("w")  # 10분: 아직
    assert Message.objects.get(pk=message.pk).status == "accepted"
    fake.results["fake-1"] = Delivery.DELIVERED
    clock.advance(1200)
    worker.run_once("w")  # 30분: 전달
    message.refresh_from_db()
    assert (message.status, message.accepted_at) == ("delivered", START)
    assert message.delivered_at == START + timedelta(minutes=30)
    assert fake.status_calls == ["fake-1", "fake-1"]
    assert not Message.objects.filter(fallback_of=message).exists()


def test_undecided_after_24_hours_is_unknown(
    tenant: Tenant, fake: FakeChannel, clock: FixedClock, caplog: pytest.LogCaptureFixture
) -> None:
    message = _remind()
    worker.run_once("w")
    for minutes in (10, 30, 120, 360, 1440):
        clock.at = START + timedelta(minutes=minutes)
        worker.run_once("w")
    message.refresh_from_db()
    assert message.status == "unknown"
    assert len(fake.status_calls) == 5
    assert any(r.name == "sandcorp_kit.ops" and r.levelno == logging.ERROR for r in caplog.records)


# --- 예약 취소·변경 ---


def test_cancel_and_reschedule_while_queued(
    tenant: Tenant, fake: FakeChannel, clock: FixedClock
) -> None:
    later = START + timedelta(days=1)
    message = _remind(due_at=later)
    service.reschedule(message, later + timedelta(hours=1))
    clock.at = later
    worker.run_once("w")
    assert fake.sent == []
    clock.at = later + timedelta(hours=1)
    worker.run_once("w")
    assert len(fake.sent) == 1
    with pytest.raises(service.MessageNotQueued):
        service.cancel(message)
    other = _remind(due_at=later + timedelta(days=1), idempotency_key="other")
    service.cancel(other)
    clock.at = later + timedelta(days=2)
    worker.run_once("w")
    assert len(fake.sent) == 1
    assert Message.objects.get(pk=other.pk).status == "cancelled"


def test_cancel_refused_once_worker_claimed(tenant: Tenant, clock: FixedClock) -> None:
    message = _remind()
    worker.claim("w")  # 워커가 집었다(보내는 중)
    with pytest.raises(service.MessageNotQueued):
        service.reschedule(message, START + timedelta(hours=1))


# --- 결과 웹훅 벡터 ---

WEBHOOK = load("notify/solapi-webhook.json")
FIX = WEBHOOK["fixtures"]


@pytest.mark.parametrize(
    "case",
    cases(WEBHOOK, {"provider_result", "tamper", "now_offset", "message_tenant", "repeat"}),
)
def test_solapi_webhook_vector(tenant: Tenant, fake: FakeChannel, case: Case) -> None:
    other = Tenant.objects.create(slug="byeol", name="별")
    owner = other if case.get("message_tenant") == "other" else tenant
    with with_tenant(owner):
        template = Template.objects.get(key="remind") if owner == tenant else None
        if template is None:
            template = Template(
                key="remind",
                channel="alimtalk",
                body="x",
                kakao_status="approved",
                fallback_template=FIX["message"]["fallback_template"],
            )
            template.save()
        message = Message(
            recipient="01000000001",
            channel="alimtalk",
            template=template,
            vars={"student": "가상 학생"},
            body="x",
            status="accepted",
            provider_id=FIX["message"]["provider_id"],
            adapter="solapi",  # 첫 발송 때 고정한 계정(M0.1 「기록 해석」)
            account_id="solapi-test",
            idempotency_key="m1",
            due_at=START,
            created_at=START,
            accepted_at=START,
        )
        message.save()
    with with_tenant(tenant):
        endpoint = register_endpoint()
    endpoint.secret = "other-secret" if case.get("tamper") == "wrong_secret" else FIX["secret"]
    endpoint.save()
    body = FIX["body"].encode()
    headers = {"X-Solapi-Signature": FIX["signature"], "X-Solapi-Event-Name": FIX["event"]}
    if case.get("tamper") == "body_byte":
        body = body.replace(b"3107", b"3108")
    if case.get("tamper") == "no_signature":
        del headers["X-Solapi-Signature"]
    if case.get("tamper") == "legacy_secret_only":
        del headers["X-Solapi-Signature"]
        headers["X-Solapi-Secret"] = "0" * 40
    fake.results[FIX["message"]["provider_id"]] = Delivery(case["provider_result"])
    at = datetime.fromtimestamp(FIX["t"] + case.get("now_offset", 0), tz=UTC)
    client = Client()
    with use_clock(FixedClock(at)):
        for _ in range(case.get("repeat", 1)):
            response = client.post(
                f"/kit/notify/webhooks/solapi/{endpoint.pk}/",
                body,
                content_type="application/json",
                headers={**headers, "X-Request-ID": case["name"]},
            )
        worker.run_once("w")
        worker.run_once("w")
    message.refresh_from_db()
    security = AuditEvent.objects.filter(
        kind="security", action="notify.webhook", request_id=case["name"]
    ).first()
    got = {
        "http": response.status_code,
        "status_queries": len(fake.status_calls),
        "message": message.status,
        # 대체 메시지는 원본과 같은 테넌트 — 그 테넌트 밖에서 세려고 기본 관리자를 쓴다.
        "fallbacks": Message._base_manager.filter(fallback_of=message).count(),
        "security": None if security is None else security.meta.get("reason"),
    }
    assert got == case["expect"]
    if got["fallbacks"]:
        assert [s.channel for s in fake.sent] == ["sms"]
    else:
        assert fake.sent == []


# ── 리뷰 고침 ─────────────────────────────────────────────────────────


@pytest.mark.parametrize("header", ["t=²,v1=abc", "t=１２,v1=abc", "t=1773111600,v1=é"])
def test_malformed_signature_header_is_400(tenant: Tenant, header: str) -> None:
    """유니코드 숫자 `t`·비 ASCII `v1` 은 500 이 아니라 400(보안 기록)."""
    with with_tenant(tenant):
        endpoint = register_endpoint()
    response = Client().post(
        f"/kit/notify/webhooks/solapi/{endpoint.pk}/",
        b"[]",
        content_type="application/json",
        headers={"X-Solapi-Signature": header},
    )
    assert (response.status_code, response.json()["error"]) == (400, "invalid_args")
    assert AuditEvent.objects.filter(meta__reason="signature_malformed").count() == 1


@pytest.mark.parametrize(
    ("known", "header", "status", "code", "reason"),
    [
        (False, None, 404, "not_found", None),
        (True, None, 401, "invalid_signature", "signature_missing"),
        (True, "t=x,v1=abc", 400, "invalid_args", "signature_malformed"),
        (True, f"t=1,v1={'0' * 64}", 401, "invalid_signature", "signature_expired"),
    ],
)
def test_webhook_refusals_that_need_no_body_do_not_read_it(
    tenant: Tenant,
    known: bool,
    header: str | None,
    status: int,
    code: str,
    reason: str | None,
) -> None:
    """Django 본문 한도를 넘는 본문이어도 상태·JSON 오류·보안 기록이 그대로다."""
    with with_tenant(tenant):
        endpoint = register_endpoint()
    with override_settings(MIDDLEWARE=[], DATA_UPLOAD_MAX_MEMORY_SIZE=1):
        response = Client().post(
            f"/kit/notify/webhooks/solapi/{endpoint.pk if known else 'nope'}/",
            b"[]",
            content_type="application/json",
            headers={} if header is None else {"X-Solapi-Signature": header},
        )
    assert (response.status_code, response.json()["error"]) == (status, code)
    found = AuditEvent.objects.filter(action="notify.webhook")
    assert [event.meta["reason"] for event in found] == ([] if reason is None else [reason])


def test_unsigned_event_name_cannot_bypass_dedupe(tenant: Tenant, fake: FakeChannel) -> None:
    """멱등 키는 서명된 본문에서만 — 서명 밖 `X-Solapi-Event-Name` 을 바꿔도 조회 한 번."""
    from sandcorp_kit.core.models import Outbox
    from sandcorp_kit.notify.delivery import STATUS_TOPIC

    with with_tenant(tenant):
        template = Template.objects.get(key="remind")
        Message(
            recipient="01000000001",
            channel="alimtalk",
            template=template,
            vars={"student": "가상 학생"},
            body="x",
            status="accepted",
            provider_id=FIX["message"]["provider_id"],
            adapter="solapi",  # 첫 발송 때 고정한 계정(M0.1 「기록 해석」)
            account_id="solapi-test",
            idempotency_key="m1",
            due_at=START,
            created_at=START,
            accepted_at=START,
        ).save()
        endpoint = register_endpoint()
    endpoint.secret = FIX["secret"]
    endpoint.save()
    client = Client()
    with use_clock(FixedClock(datetime.fromtimestamp(FIX["t"], tz=UTC))):
        for name in ("SINGLE-REPORT", "OTHER", ""):
            response = client.post(
                f"/kit/notify/webhooks/solapi/{endpoint.pk}/",
                FIX["body"].encode(),
                content_type="application/json",
                headers={"X-Solapi-Signature": FIX["signature"], "X-Solapi-Event-Name": name},
            )
            assert response.status_code == 200
    assert (
        Outbox.objects.filter(topic=STATUS_TOPIC, idempotency_key__startswith="webhook:").count()
        == 1
    )


def test_fallback_respects_opt_out_for_ad(
    tenant: Tenant, fake: FakeChannel, clock: FixedClock
) -> None:
    """대체 발송도 수신 거부를 거른다(광고 — 저장 검사를 우회해 만든 알림톡 광고 템플릿으로)."""
    message = _remind()
    with with_tenant(tenant):
        Template.objects.filter(key="remind").update(purpose="ad")  # check_tenancy: allow — 시험
        OptOut.objects.create(recipient=message.recipient)
    worker.run_once("w")
    fake.results["fake-1"] = Delivery.FAILED
    clock.advance(600)
    worker.run_once("w")
    worker.run_once("w")
    message.refresh_from_db()
    assert message.status == "failed"
    assert not Message.objects.filter(fallback_of=message).exists()
    assert [s.channel for s in fake.sent] == ["alimtalk"]


def test_compat_vector_message_delivered(
    tenant: Tenant, fake: FakeChannel, clock: FixedClock
) -> None:
    """호환 벡터 `core/events/notify.message.delivered.json`."""
    with event_compat.recording("notify.message.delivered") as seen:
        _remind()
        worker.run_once("w")
        fake.results["fake-1"] = Delivery.DELIVERED
        clock.advance(1800)
        worker.run_once("w")
    event_compat.check("polled", seen, "notify.message.delivered")


def test_solapi_webhook_does_not_ask_for_a_csrf_token(db: None) -> None:
    response = Client(enforce_csrf_checks=True).post(
        "/kit/notify/webhooks/solapi/none/", b"[]", content_type="application/json"
    )
    assert (response.status_code, response.json()["error"]) == (404, "not_found")
