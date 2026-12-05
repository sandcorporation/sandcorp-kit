"""접수 스팸 제한 — honeypot·IP 시도 표(spec/modules/inquiry.md 「스팸 제한」).

한도(창·횟수)·IP 해석(신뢰 프록시)·원본 IP 없음·트랜잭션 경계(자동 커밋 셈)·honeypot·동시 경합을
입구(공개 HTTP·서비스 직접 호출·주기 작업·시스템 점검)마다 본다.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

import pytest
from django.core.checks import run_checks
from django.db import connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.test import Client, override_settings

from sandcorp_kit.audit.models import AuditEvent
from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.errors import KitConfigError, Rejected, Transient
from sandcorp_kit.inquiry import service
from sandcorp_kit.inquiry.attempts import ip_digest, purge_expired
from sandcorp_kit.inquiry.errors import RateLimited
from sandcorp_kit.inquiry.models import Inquiry, SubmitAttempt
from sandcorp_kit.inquiry.service import Submission, submit
from sandcorp_kit.jobs.registry import get as registered_job
from tests.inquiry_helpers import (
    DASOM,
    HANBIT,
    INPUT,
    Sites,
    inquiry_settings,
    received,
)

if TYPE_CHECKING:
    from django.test.client import _MonkeyPatchedWSGIResponse as Response

pytestmark = pytest.mark.django_db

SUBMIT = "/kit/inquiry/submit/"
IP = "203.0.113.7"
OTHER_IP = "203.0.113.8"
PROXY = "10.1.2.3"
START = datetime(2026, 1, 1, tzinfo=UTC)  # 900 초 창의 시작
WINDOW_INDEX = int(START.timestamp()) // 900
DEFAULTS: dict[str, object] = {"ALLOW_ATOMIC": True}  # 창 900 · 5회(기본)
STRICT: dict[str, object] = {"MAX": 5}  # `ALLOW_ATOMIC` 없음 — 바깥 `atomic` 안 호출을 거부


def entry(**changes: str) -> Submission:
    return Submission(**{**INPUT, **changes})


def post(
    data: object = INPUT,
    *,
    ip: str = IP,
    headers: Mapping[str, str] = HANBIT,
) -> Response:
    return Client().post(
        SUBMIT, data=data, content_type="application/json", headers=headers, REMOTE_ADDR=ip
    )


def attempt_rows() -> list[tuple[str, int]]:
    """시도 표를 DB 에서 그대로(테넌트 문맥 없이) 읽는다."""
    with connection.cursor() as cursor:
        key = connection.ops.quote_name("key")
        cursor.execute(f"SELECT {key}, count FROM kit_inquiry_submitattempt ORDER BY id")
        return [(str(key), int(count)) for key, count in cursor.fetchall()]


def total_count() -> int:
    return sum(count for _, count in attempt_rows())


def stored() -> int:
    """접수된 문의 수(모든 테넌트)."""
    return Inquiry._base_manager.count()


def kit_with_audit(**audit: object) -> dict[str, Any]:  # Any: 설정 JSON 모양
    kit = inquiry_settings(limit=DEFAULTS)
    return {**kit, "AUDIT": {**kit.get("AUDIT", {}), **audit}}


@pytest.fixture
def defaults(settings: Any) -> None:  # Any: pytest-django 설정 대리자
    """기본 한도(15분 5회)로 되돌린다(이 폴더의 시험 설정은 큰 `MAX`)."""
    settings.SANDCORP_KIT = inquiry_settings(limit=DEFAULTS)


# --- 한도 ---


@pytest.mark.usefixtures("defaults")
def test_same_ip_over_default_limit_gets_429_with_retry_after(sites: Sites) -> None:
    with use_clock(FixedClock(START)):
        assert [post().status_code for _ in range(5)] == [201] * 5
        blocked = post()
    assert blocked.status_code == 429
    assert blocked.json()["error"] == "rate_limited"
    assert blocked["Retry-After"] == "900"  # 창이 끝날 때까지 — 창 시작 순간이라 전부
    assert stored() == 5  # 막힌 접수는 저장되지 않는다


@pytest.mark.usefixtures("defaults")
def test_retry_after_is_the_time_left_in_the_window(sites: Sites) -> None:
    clock = FixedClock(START)
    with use_clock(clock):
        for _ in range(5):
            post()
        clock.advance(400)
        assert post()["Retry-After"] == "500"


@pytest.mark.usefixtures("defaults")
def test_other_ip_and_other_tenant_are_not_affected(sites: Sites) -> None:
    with use_clock(FixedClock(START)):
        for _ in range(5):
            post()
        assert post().status_code == 429
        assert post(ip=OTHER_IP).status_code == 201  # 다른 IP
        assert post(headers=DASOM).status_code == 201  # 같은 IP, 다른 테넌트
    tenants = SubmitAttempt._base_manager.values_list("tenant__slug", flat=True)
    assert sorted(tenants) == ["dasom", "hanbit", "hanbit"]  # 한빛은 IP 둘, 다솜은 하나


@pytest.mark.usefixtures("defaults")
def test_the_window_passing_allows_again(sites: Sites) -> None:
    clock = FixedClock(START)
    with use_clock(clock):
        for _ in range(5):
            post()
        assert post().status_code == 429
        clock.advance(899)
        assert post().status_code == 429  # 아직 같은 창
        clock.advance(1)
        assert post().status_code == 201  # 다음 창 — 새 행


def test_limit_comes_from_the_setting(sites: Sites) -> None:
    limit = {**DEFAULTS, "WINDOW": 3600, "MAX": 2}
    with (
        override_settings(SANDCORP_KIT=inquiry_settings(limit=limit)),
        use_clock(FixedClock(START)),
    ):
        assert [post().status_code for _ in range(3)] == [201, 201, 429]
        assert post()["Retry-After"] == "3600"


def test_a_429_leaves_the_attempt_counted(sites: Sites) -> None:
    with override_settings(SANDCORP_KIT=inquiry_settings(limit={**DEFAULTS, "MAX": 1})):
        for _ in range(3):
            post()
    assert total_count() == 3


# --- IP 해석(audit TRUSTED_PROXIES 규칙) ---


@pytest.mark.usefixtures("defaults")
def test_forged_forwarded_for_outside_trusted_proxies_does_not_bypass(sites: Sites) -> None:
    """신뢰 프록시가 없으면 `X-Forwarded-For` 는 보지 않는다 — 값을 바꿔도 같은 IP 로 센다."""
    with use_clock(FixedClock(START)):
        for n in range(5):
            answer = post(headers={**HANBIT, "X-Forwarded-For": f"198.51.100.{n}"})
            assert answer.status_code == 201
        spoofed = post(headers={**HANBIT, "X-Forwarded-For": "198.51.100.99"})
    assert spoofed.status_code == 429
    assert [key for key, _ in attempt_rows()] == [f"{ip_digest(IP)}:{WINDOW_INDEX}"]


@pytest.mark.usefixtures("defaults")
def test_trusted_proxy_forwarded_for_is_the_counted_address(sites: Sites) -> None:
    proxied = {**HANBIT, "X-Forwarded-For": "198.51.100.1"}
    with (
        override_settings(SANDCORP_KIT=kit_with_audit(TRUSTED_PROXIES=["10.0.0.0/8"])),
        use_clock(FixedClock(START)),
    ):
        assert [post(ip=PROXY, headers=proxied).status_code for _ in range(5)] == [201] * 5
        assert post(ip=PROXY, headers=proxied).status_code == 429  # 헤더의 주소로 셌다
        other = {**HANBIT, "X-Forwarded-For": "198.51.100.2"}
        assert post(ip=PROXY, headers=other).status_code == 201  # 같은 프록시 뒤 다른 손님
        # 왼쪽 값을 꾸며도 오른쪽(프록시가 붙인) 주소로 센다
        forged = {**HANBIT, "X-Forwarded-For": "192.0.2.77, 198.51.100.1"}
        assert post(ip=PROXY, headers=forged).status_code == 429
    digests = {key.split(":")[0] for key, _ in attempt_rows()}
    assert digests == {ip_digest("198.51.100.1"), ip_digest("198.51.100.2")}


# --- 원본 IP 가 없다 ---


@pytest.mark.usefixtures("defaults")
def test_no_raw_ip_in_attempts_logs_or_errors(
    sites: Sites, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    with override_settings(SANDCORP_KIT=kit_with_audit(IP_STORAGE="omit")):
        answers = [post() for _ in range(6)]
    assert answers[-1].status_code == 429
    shown = [
        repr(attempt_rows()),
        caplog.text,
        *(a.content.decode() for a in answers),
        *(str(a.headers) for a in answers),
    ]
    assert not [text for text in shown if IP in text]
    assert attempt_rows()[0][0].startswith(ip_digest(IP))
    assert len(ip_digest(IP)) == 24


def test_digest_hides_the_address_and_depends_on_the_secret() -> None:
    assert ip_digest(IP) == ip_digest(f" {IP} ")
    assert ip_digest(IP) != ip_digest(OTHER_IP)
    assert IP not in ip_digest(IP)
    first = ip_digest(IP)
    with override_settings(SECRET_KEY="another-secret-key-for-this-test-only-0123456789"):
        assert ip_digest(IP) != first


@pytest.mark.parametrize("mode", ["raw", "hash"])
def test_audit_ip_follows_audit_ip_storage(sites: Sites, mode: str) -> None:
    """접수 감사의 IP 는 audit `IP_STORAGE` 를 따른다(raw 면 원본, hash 면 해시)."""
    with override_settings(SANDCORP_KIT=kit_with_audit(IP_STORAGE=mode)):
        assert post().status_code == 201
    kept = AuditEvent.objects.get(action="inquiry.submitted").ip
    if mode == "raw":
        assert kept == IP
    else:
        assert kept != IP and IP not in kept and len(kept) == 32
    assert IP not in repr(attempt_rows())  # 시도 표는 어느 쪽이든 해시만


# --- 입력 오류·honeypot·직접 호출 ---


def test_input_error_still_counts_the_attempt(in_hanbit: Sites) -> None:
    with pytest.raises(Rejected):
        submit(entry(name=""), ip=IP)
    assert total_count() == 1
    assert stored() == 0


def test_honeypot_saves_nothing_answers_like_success_and_counts(sites: Sites) -> None:
    real = post()
    trapped = post({**INPUT, "website": "https://spam.example"}, ip=OTHER_IP)
    assert (trapped.status_code, trapped.json()) == (real.status_code, real.json())
    assert stored() == 1  # 진짜 하나뿐
    assert AuditEvent.objects.filter(action="inquiry.submitted").count() == 1
    assert total_count() == 2  # 봇의 시도도 센다


def test_honeypot_hides_input_errors_and_empty_value_is_not_filled(sites: Sites) -> None:
    junk = post({"name": 1, "body": [], "website": " "})  # 봇은 입력 오류로 알아채지 못한다
    assert (junk.status_code, junk.json()) == (201, {"status": "received"})
    assert stored() == 0
    assert post({"website": ""}).status_code == 400  # 빈 칸은 찬 것이 아니다 — 보통 검사


@pytest.mark.usefixtures("defaults")
def test_honeypot_hits_use_up_the_limit(sites: Sites) -> None:
    with use_clock(FixedClock(START)):
        for _ in range(5):
            assert post({**INPUT, "website": "x"}).status_code == 201
        assert post().status_code == 429  # 봇이 채운 시도로 한도가 찼다
    assert stored() == 0


def test_honeypot_field_name_comes_from_the_setting(sites: Sites) -> None:
    with override_settings(
        SANDCORP_KIT=inquiry_settings(limit=DEFAULTS, HONEYPOT_FIELD="homepage")
    ):
        assert post({**INPUT, "homepage": "x"}).status_code == 201
        assert stored() == 0
        unknown = post({**INPUT, "website": "x"})  # 기본 이름은 이제 모르는 칸
    assert (unknown.status_code, unknown.json()["fields"]) == (400, {"website": ["not_allowed"]})


def test_service_honeypot_returns_none_and_counts(in_hanbit: Sites) -> None:
    assert submit(Submission(**{**INPUT, "honeypot": "x"}), ip=IP) is None
    assert stored() == 0
    assert total_count() == 1


@pytest.mark.usefixtures("defaults")
def test_direct_submit_has_the_same_limit_and_requires_ip(in_hanbit: Sites) -> None:
    with use_clock(FixedClock(START)):
        for _ in range(5):
            received(entry(), ip=IP)
        with pytest.raises(RateLimited) as caught:
            submit(entry(), ip=IP)
        assert caught.value.retry_after == 900
        assert isinstance(caught.value, Transient)
        received(entry(), ip=OTHER_IP)
    with pytest.raises(TypeError):
        submit(entry())  # type: ignore[call-arg]


def test_empty_ip_is_one_shared_unknown_slot(in_hanbit: Sites) -> None:
    with override_settings(SANDCORP_KIT=inquiry_settings(limit={**DEFAULTS, "MAX": 2})):
        received(entry(), ip="")
        received(entry(), ip="  ")
        with pytest.raises(RateLimited):
            submit(entry(), ip="unknown")
    assert len(attempt_rows()) == 1


# --- 트랜잭션 경계(자동 커밋 셈) ---


@pytest.mark.django_db(transaction=True)
def test_inside_an_outer_atomic_is_a_config_error_with_no_attempt(sites: Sites) -> None:
    with override_settings(SANDCORP_KIT=inquiry_settings(limit=STRICT)), with_tenant(sites.hanbit):
        with transaction.atomic(), pytest.raises(KitConfigError):
            submit(entry(), ip=IP)
        assert total_count() == 0  # 거부는 시도를 늘리지 않는다
        assert Inquiry.objects.count() == 0


@pytest.mark.django_db(transaction=True)
def test_outside_atomic_a_rolled_back_submission_keeps_the_attempt(
    sites: Sites, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(_action: str, _inquiry: Inquiry) -> None:
        raise RuntimeError("감사 기록 실패")

    with override_settings(SANDCORP_KIT=inquiry_settings(limit=STRICT)), with_tenant(sites.hanbit):
        with pytest.raises(Rejected):
            submit(entry(name=""), ip=IP)  # 입력 오류
        monkeypatch.setattr(service, "_audit", broken)
        with pytest.raises(RuntimeError):
            submit(entry(), ip=IP)  # 접수가 롤백된다
        assert Inquiry.objects.count() == 0
        assert total_count() == 2  # 둘 다 센 채 남았다
        monkeypatch.undo()
        assert received(entry(), ip=IP).pk
        assert total_count() == 3


@pytest.mark.django_db(transaction=True)
def test_429_keeps_the_attempt_under_atomic_requests(
    sites: Sites, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`ATOMIC_REQUESTS=True` 앱: 뷰가 `non_atomic_requests` 라 429 가 시도를 되돌리지 않는다."""
    monkeypatch.setitem(connection.settings_dict, "ATOMIC_REQUESTS", True)
    with override_settings(SANDCORP_KIT=inquiry_settings(limit={"MAX": 2})):
        assert [post().status_code for _ in range(4)] == [201, 201, 429, 429]
    assert total_count() == 4
    assert stored() == 2


# --- 점검·주기 작업·마이그레이션 ---


def test_system_check_rejects_allow_atomic_outside_tests_and_bad_limits() -> None:
    def ids() -> set[str]:
        return {str(m.id) for m in run_checks()}

    assert not {i for i in ids() if i.startswith("kit_inquiry.")}  # 시험 설정은 켜도 된다
    prod = {**inquiry_settings(limit=DEFAULTS), "TESTING": False}
    with override_settings(SANDCORP_KIT=prod):
        assert "kit_inquiry.E003" in ids()
    with override_settings(SANDCORP_KIT={**prod, "INQUIRY": {"LIMIT": {"MAX": 5}}}):
        assert "kit_inquiry.E003" not in ids()  # 운영 설정 — 켜지 않으면 통과
    for bad in ({"WINDOW": 0}, {"MAX": "5"}, {"MAX": True}):
        with override_settings(SANDCORP_KIT=inquiry_settings(limit=bad)):
            assert "kit_inquiry.E002" in ids()


def test_purge_job_is_registered_and_drops_only_expired_rows_of_the_tenant(sites: Sites) -> None:
    job = registered_job("inquiry.attempts.purge")
    assert job is not None and job.scope == "tenant"
    clock = FixedClock(START)
    with override_settings(SANDCORP_KIT=inquiry_settings(limit=DEFAULTS)), use_clock(clock):
        with with_tenant(sites.dasom):
            received(entry(), ip=IP)
        with with_tenant(sites.hanbit):
            received(entry(), ip=IP)
            clock.advance(1799)  # 창 둘이 끝나기 직전(2 * 900 - 1)
            received(entry(), ip=OTHER_IP)
            assert purge_expired() == 0
            clock.advance(2)
            assert purge_expired() == 1  # 처음 행만 — 지난 창
            assert SubmitAttempt.objects.count() == 1
        with with_tenant(sites.dasom):
            assert SubmitAttempt.objects.count() == 1  # 다른 테넌트의 행은 그 테넌트 몫


@pytest.mark.django_db(transaction=True)
def test_attempt_table_migration_rolls_back_and_forward() -> None:
    executor = MigrationExecutor(connection)
    try:
        executor.migrate([("kit_inquiry", "0002_sealed_unreadable")])
        names = connection.introspection.table_names()
        assert "kit_inquiry_submitattempt" not in names
        assert "kit_inquiry_inquiry" in names  # 앞 표는 그대로
    finally:
        executor = MigrationExecutor(connection)
        executor.migrate(executor.loader.graph.leaf_nodes("kit_inquiry"))
    assert "kit_inquiry_submitattempt" in connection.introspection.table_names()


# --- 동시 경합(PostgreSQL·MySQL) ---


@pytest.mark.django_db(transaction=True)
@pytest.mark.skipif(connection.vendor == "sqlite", reason="경합 시험은 PostgreSQL·MySQL")
def test_concurrent_submissions_never_pass_the_limit(sites: Sites) -> None:
    workers = 12
    results: list[str] = []
    errors: list[BaseException] = []
    start = threading.Barrier(workers)
    guard = threading.Lock()

    def run() -> None:
        outcome = "passed"
        try:
            start.wait()
            with with_tenant(sites.hanbit):
                submit(entry(), ip=IP)
        except RateLimited:
            outcome = "limited"
        except BaseException as error:  # 시험이 모은다
            with guard:
                errors.append(error)
            return
        finally:
            connection.close()
        with guard:
            results.append(outcome)

    with (
        override_settings(SANDCORP_KIT=inquiry_settings(limit=STRICT)),
        use_clock(FixedClock(START)),  # 창 경계가 시험 도중 넘어가지 않게
    ):
        with with_tenant(sites.hanbit):
            # 감사 사슬 머리를 먼저 만든다(머리가 없을 때의 동시 첫 기록은 MySQL 교착 — 감사 쪽 몫)
            received(entry(), ip=OTHER_IP)
        threads = [threading.Thread(target=run) for _ in range(workers)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=8)
    assert errors == []
    assert sorted(results) == ["limited"] * (workers - 5) + ["passed"] * 5
    assert stored() == 5 + 1  # 한도를 넘어 저장된 접수 0(+ 사슬 머리용 다른 IP 하나)
    assert total_count() == workers + 1  # 시도는 전부 셌다
    assert len(attempt_rows()) == 2  # 행은 IP 마다 하나 — 유일 충돌한 요청은 UPDATE 로 돌았다
