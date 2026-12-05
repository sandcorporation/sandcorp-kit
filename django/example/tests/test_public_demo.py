"""공개 데모(K33, D5) — 가짜 데이터만·매일 초기화·악용 방지.

입구마다 성공·거부를 본다: 체험 계정 로그인, 끈 입구(가입·비밀번호·재설정·소셜·클라이언트 등록),
IP 쓰기 한도, 업로드 크기·일 한도, PDF 한도, 방문자별 임시 테넌트(만료·분리), 매일 초기화(작업),
상태·robots.
"""

import hashlib
import re
import runpy
import time
from datetime import timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from booking.models import Booking, Student
from django.core.management import call_command
from django.test import Client
from public import conf, josa, memory, reset, visitors
from public.models import Counter, VisitorTenant

from sandcorp_kit.core.clock import FixedClock, now, use_clock
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.models import Tenant
from sandcorp_kit.jobs import registry
from sandcorp_kit.storage.fake import STORE, FakeStorage
from sandcorp_kit.storage.models import StoredFile

pytestmark = pytest.mark.django_db

PASSWORD = "demo-pass-1234"
JSON = "application/json"
DENIED = (400, 401, 403)  # 테넌트 없음(400)·로그인 없음(401)·권한 없음(403)


@pytest.fixture
def public(settings: Any) -> dict[str, object]:
    """공개 모드 설정 — 한도는 시험이 줄인다."""
    section: dict[str, object] = {"PASSWORD": PASSWORD, "WRITE_PER_MINUTE": 1000}
    kit = dict(settings.SANDCORP_KIT)
    kit["DEMO_PUBLIC"] = section
    kit["TENANT_RESOLVERS"] = [
        "sandcorp_kit.core.tenancy.from_token_claim",
        "public.resolver.from_visitor",
    ]
    kit["AUTH"] = {**kit["AUTH"], "PROVIDERS": {}}
    settings.SANDCORP_KIT = kit
    return section


@pytest.fixture
def bare_seed(monkeypatch: pytest.MonkeyPatch) -> None:
    """방문자 테넌트에 직원 계정·역할만 둔다 — 한도·업로드 시험은 수업·예약·상품·규칙 시드가
    필요 없다(시드 하나가 쿼리 800개라 로그인마다 0.3초씩 들었다)."""
    from booking import automation
    from booking.management.commands import demo_seed

    from sandcorp_kit.ai import rules

    for name in ("install_templates", "_seed_bookings", "_seed_catalog", "_seed_summary"):
        monkeypatch.setattr(demo_seed, name, lambda *a, **k: None)
    monkeypatch.setattr(automation, "install_rules", lambda *a, **k: None)
    monkeypatch.setattr(automation, "fire_unpaid", lambda *a, **k: None)
    monkeypatch.setattr(rules, "process_due", lambda *a, **k: None)


def _browser(ip: str = "10.0.0.1") -> Client:
    return Client(REMOTE_ADDR=ip)


def _login(client: Client, username: str = "director") -> int:
    body = {"username": username, "password": PASSWORD}
    return client.post("/kit/auth/login/", body, content_type=JSON).status_code


def _bookings(client: Client) -> list[dict[str, Any]]:
    response = client.get("/api/bookings", headers={"X-Tenant": "hanbit"})
    assert response.status_code == 200, response.content
    items: list[dict[str, Any]] = response.json()["items"]
    return items


def _error(response: Any) -> str:
    return str(response.json()["error"])


# --- 상태·robots ---
def test_status_is_off_without_public_mode(client: Client) -> None:
    assert client.get("/api/demo/status").json() == {"public": False}
    assert "X-Robots-Tag" not in client.get("/api/demo/status")


def test_status_in_public_mode_shows_next_reset_and_accounts(public: dict[str, object]) -> None:
    with use_clock(FixedClock(now().replace(hour=10, minute=0, second=0, microsecond=0))):
        body = _browser().get("/api/demo/status").json()
    assert body["public"] is True
    assert body["next_reset_at"].endswith("+09:00") and "T04:00:00" in body["next_reset_at"]
    assert [a["username"] for a in body["accounts"]] == ["owner", "director", "teacher", "viewer"]
    assert body["visitor_expires_at"] is None


def test_robots_blocks_everything_and_responses_are_noindex(public: dict[str, object]) -> None:
    browser = _browser()
    assert browser.get("/robots.txt").content.decode() == "User-agent: *\nDisallow: /\n"
    assert browser.get("/api/demo/status")["X-Robots-Tag"] == "noindex, nofollow"


def test_status_gives_one_login_button_text_per_account_with_the_right_particle(
    public: dict[str, object],
) -> None:
    body = _browser().get("/api/demo/status").json()
    assert [a["button"] for a in body["accounts"]] == [
        "원장으로 체험",
        "관리자로 체험",
        "강사로 체험",
        "열람자로 체험",
    ]
    assert body["password"] == PASSWORD


def test_josa_euro_picks_ro_or_euro_by_final_consonant() -> None:
    assert josa.euro("관리자") == "관리자로"  # 받침 없음
    assert josa.euro("서울") == "서울로"  # ㄹ 받침
    assert josa.euro("원장") == "원장으로"  # 그 밖의 받침
    assert josa.euro("회원") == "회원으로"
    assert josa.euro("admin") == "admin로" and josa.euro("") == "로"  # 한글이 아님


def test_seed_is_dated_by_today_in_public_mode_so_dashboard_and_summary_agree(
    public: dict[str, object],
) -> None:
    from booking import dashboard
    from booking.ui_api import _summary

    at = now().replace(hour=10, minute=0, second=0, microsecond=0)
    with use_clock(FixedClock(at)):
        assert conf.seed_day() == at.astimezone(ZoneInfo("Asia/Seoul")).date()
        visitors.create()
        tenant = Tenant.objects.exclude(slug="hanbit").get()
        with with_tenant(tenant):
            counts = dashboard.today_counts()
            summary = _summary(str(counts["date"]))
    # 오늘 화면에 볼거리가 있다: 오늘 예약 넷(확정 대기 1·확정 2·취소 1), 확정 대기 전체는 셋.
    assert (counts["total"], counts["requested"], counts["confirmed"], counts["cancelled"]) == (
        4,
        1,
        2,
        1,
    )
    assert summary is not None
    assert "확정 대기 3건" in str(summary["text"])


def test_seed_keeps_fixed_dates_when_the_demo_clock_is_pinned(
    public: dict[str, object], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DEMO_NOW", "2026-11-28T18:00:00+09:00")
    assert conf.seed_day() is None


def test_next_reset_is_04_kst() -> None:
    from datetime import datetime
    from zoneinfo import ZoneInfo

    kst = ZoneInfo("Asia/Seoul")
    assert reset.next_reset(datetime(2026, 12, 2, 3, 59, tzinfo=kst)) == datetime(
        2026, 12, 2, 4, 0, tzinfo=kst
    )
    assert reset.next_reset(datetime(2026, 12, 2, 4, 0, tzinfo=kst)) == datetime(
        2026, 12, 3, 4, 0, tzinfo=kst
    )


# --- 끈 입구 ---
@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("post", "/kit/auth/password/"),
        ("post", "/kit/auth/password/reset/"),
        ("post", "/kit/auth/password/reset/confirm/"),
        ("get", "/kit/auth/social/kakao/start/"),
        ("post", "/kit/auth/signup/"),
        ("post", "/signup"),
        ("post", "/register"),
        ("post", "/oauth/register"),
    ],
)
def test_closed_entrances_are_refused(public: dict[str, object], method: str, path: str) -> None:
    response = getattr(_browser(), method)(path, {}, content_type=JSON)
    assert response.status_code == 403
    assert _error(response) == "demo_disabled"


def test_password_reset_is_open_outside_public_mode(client: Client) -> None:
    response = client.post(
        "/kit/auth/password/reset/", {"email": "x@example.com"}, content_type=JSON
    )
    assert response.status_code != 403


def test_social_providers_are_not_configured_in_public_mode(
    public: dict[str, object], settings: Any
) -> None:
    assert settings.SANDCORP_KIT["AUTH"]["PROVIDERS"] == {}


# --- 체험 계정 로그인·방문자 임시 테넌트 ---
def test_shared_accounts_log_in_each_in_their_own_tenant(public: dict[str, object]) -> None:
    owner, viewer = _browser("10.0.0.1"), _browser("10.0.0.2")
    assert _login(owner, "owner") == 200
    assert _login(viewer, "viewer") == 200
    assert VisitorTenant.objects.count() == 2
    assert owner.cookies[conf.COOKIE].value != viewer.cookies[conf.COOKIE].value
    # 화면이 `X-Tenant: hanbit` 를 보내도 방문자 테넌트로만 읽힌다.
    assert len(_bookings(owner)) == 7
    me = owner.get("/kit/perm/me/", headers={"X-Tenant": "hanbit"}).json()
    assert "*" in me["scopes"]
    assert viewer.get("/kit/perm/me/").json()["scopes"] == ["booking.read"]
    assert owner.get("/api/demo/status").json()["visitor_expires_at"] is not None


def test_wrong_password_never_creates_a_session_but_only_one_visitor_per_browser(
    public: dict[str, object],
    bare_seed: None,
) -> None:
    browser = _browser()
    bad = browser.post(
        "/kit/auth/login/", {"username": "owner", "password": "x"}, content_type=JSON
    )
    assert bad.status_code == 401
    assert _login(browser, "director") == 200
    assert _login(browser, "owner") == 200  # 같은 브라우저는 같은 체험 공간
    assert VisitorTenant.objects.count() == 1


def test_visitors_free_text_is_not_visible_to_other_visitors(public: dict[str, object]) -> None:
    alice, bob = _browser("10.0.0.1"), _browser("10.0.0.2")
    _login(alice)
    _login(bob)
    first = _bookings(alice)[0]
    patched = alice.patch(
        f"/api/bookings/{first['id']}", {"memo": "앨리스만 보는 메모"}, content_type=JSON
    )
    assert patched.status_code == 200, patched.content
    assert "앨리스만 보는 메모" in str(_bookings(alice))
    assert "앨리스만 보는 메모" not in str(_bookings(bob))
    assert (
        Booking._base_manager.filter(memo="앨리스만 보는 메모").count() == 1
    )  # check_tenancy: allow


def test_expired_visitor_space_is_gone_and_swept(public: dict[str, object]) -> None:
    browser = _browser()
    _login(browser)
    assert len(_bookings(browser)) == 7
    with use_clock(FixedClock(now() + timedelta(hours=2, minutes=1))):
        assert browser.get("/api/bookings").status_code in DENIED
        assert reset.sweep_expired() == 1
    assert VisitorTenant.objects.count() == 0
    assert not Tenant.objects.exclude(slug="hanbit").exists()
    assert Student._base_manager.count() == 0  # check_tenancy: allow


def test_forged_visitor_cookie_is_ignored(public: dict[str, object], bare_seed: None) -> None:
    browser = _browser()
    browser.cookies[conf.COOKIE] = "hanbit"
    call_command("demo_seed", password=PASSWORD)
    assert browser.get("/api/bookings", headers={"X-Tenant": "hanbit"}).status_code in DENIED


def test_tenant_header_alone_never_picks_a_tenant(
    public: dict[str, object], bare_seed: None
) -> None:
    call_command("demo_seed", password=PASSWORD)
    response = _browser().get("/api/bookings", headers={"X-Tenant": "hanbit"})
    assert response.status_code in DENIED


def test_visitor_spaces_are_capped(public: dict[str, object], bare_seed: None) -> None:
    public["MAX_VISITORS"] = 1
    assert _login(_browser("10.0.0.1")) == 200
    full = _browser("10.0.0.2").post(
        "/kit/auth/login/", {"username": "owner", "password": PASSWORD}, content_type=JSON
    )
    assert full.status_code == 503
    assert _error(full) == "demo_full"
    assert full["Retry-After"] == "60"


# --- 한도 ---
def test_write_limit_per_ip_then_429(public: dict[str, object], bare_seed: None) -> None:
    public["WRITE_PER_MINUTE"] = 3
    with use_clock(FixedClock(now().replace(second=5))):
        browser = _browser("10.0.0.7")
        assert _login(browser) == 200  # 쓰기 1
        for _ in range(2):
            assert browser.post("/api/demo/status", {}, content_type=JSON).status_code != 429
        blocked = browser.post("/api/demo/status", {}, content_type=JSON)
        assert blocked.status_code == 429
        assert _error(blocked) == "rate_limited"
        assert int(blocked["Retry-After"]) >= 1
        assert browser.get("/api/demo/status").status_code == 200  # 읽기는 세지 않는다
        # 다른 IP 는 따로 센다.
        assert _login(_browser("10.0.0.8")) == 200
    # 다음 분에는 다시 열린다.
    with use_clock(FixedClock(now().replace(second=5) + timedelta(minutes=1))):
        assert browser.post("/api/demo/status", {}, content_type=JSON).status_code != 429


def test_counters_hold_a_hash_not_the_ip(public: dict[str, object], bare_seed: None) -> None:
    _login(_browser("203.0.113.9"))
    assert Counter.objects.exists()
    assert not any("203.0.113.9" in key for key in Counter.objects.values_list("key", flat=True))


def _begin(client: Client, size: int) -> Any:
    return client.post(
        "/kit/storage/uploads",
        {
            "purpose": "student_attachment",
            "name": "a.pdf",
            "size": size,
            "content_type": "application/pdf",
            "sha256": hashlib.sha256(b"x").hexdigest(),
        },
        content_type=JSON,
    )


def test_upload_over_1mb_is_refused_before_any_work(
    public: dict[str, object], bare_seed: None
) -> None:
    browser = _browser()
    _login(browser)
    too_big = _begin(browser, conf.UPLOAD_MAX_BYTES + 1)
    assert too_big.status_code == 400
    assert _error(too_big) == "upload_rejected"
    assert too_big.json()["fields"] == {"size": ["too_large"]}
    assert not StoredFile._base_manager.exists()  # check_tenancy: allow


def test_signed_put_body_over_1mb_is_refused(public: dict[str, object], bare_seed: None) -> None:
    browser = _browser()
    _login(browser)
    response = browser.put(
        "/kit/storage/o/x/y/z",
        data=b"x" * (conf.UPLOAD_MAX_BYTES + 1),
        content_type="application/pdf",
    )
    assert response.status_code == 400
    assert _error(response) == "upload_rejected"


def test_uploads_per_day_per_ip(public: dict[str, object], bare_seed: None) -> None:
    public["UPLOADS_PER_DAY"] = 2
    browser = _browser()
    _login(browser)
    for _ in range(2):
        assert _begin(browser, 10).status_code != 429
    third = _begin(browser, 10)
    assert third.status_code == 429
    assert _error(third) == "rate_limited"
    other = _browser("10.0.0.9")
    _login(other)
    assert _begin(other, 10).status_code != 429


def test_pdf_rendering_is_limited_per_minute(public: dict[str, object], bare_seed: None) -> None:
    public["PDF_PER_MINUTE"] = 2
    browser = _browser()
    _login(browser)
    with use_clock(FixedClock(now().replace(second=5))):
        for _ in range(2):
            assert browser.post(
                "/api/bookings/999999/quote", {}, content_type=JSON
            ).status_code in (
                400,
                404,
            )
        blocked = browser.post("/api/bookings/999999/quote", {}, content_type=JSON)
        assert blocked.status_code == 429
        # 정산서·계약서는 같은 한도를 나눠 쓴다.
        assert (
            browser.post("/api/bookings/999999/contract", {}, content_type=JSON).status_code == 429
        )
        assert (
            browser.post("/api/settlements/2026-11/document", {}, content_type=JSON).status_code
            == 429
        )


def test_pdf_rendering_is_refused_before_the_fake_store_would_overflow(
    public: dict[str, object],
    bare_seed: None,
) -> None:
    """PDF 입구는 사용량에 만들어질 PDF 의 예약분을 더해 상한을 본다 — 넘으면 만들기 전에 503."""
    _fake_bytes()
    public["MAX_STORE_BYTES"] = 100
    public["PDF_RESERVE_BYTES"] = 109
    browser = _browser()
    _login(browser)
    for path in ("/api/bookings/999999/quote", "/api/settlements/2026-11/document"):
        full = browser.post(path, {}, content_type=JSON)
        assert (full.status_code, _error(full)) == (503, "demo_full"), path
    public["PDF_RESERVE_BYTES"] = 50  # 들어갈 자리가 있으면 보통대로 간다(없는 예약은 404·400)
    assert browser.post("/api/bookings/999999/quote", {}, content_type=JSON).status_code in (
        400,
        404,
    )
    _fake_bytes()


def test_sheets_import_shares_the_upload_size_and_day_limits(
    public: dict[str, object], bare_seed: None
) -> None:
    from django.core.files.uploadedfile import SimpleUploadedFile

    public["UPLOADS_PER_DAY"] = 2
    browser = _browser()
    _login(browser)
    url = "/kit/sheets/specs/students/imports"
    big = SimpleUploadedFile("a.xlsx", b"x" * (conf.UPLOAD_MAX_BYTES + 1))
    refused = browser.post(url, {"file": big})
    assert refused.status_code == 400
    assert _error(refused) == "upload_rejected"
    small = SimpleUploadedFile("a.xlsx", b"x")
    assert browser.post(url, {"file": small}).status_code != 429
    third = browser.post(url, {"file": SimpleUploadedFile("a.xlsx", b"x")})
    assert third.status_code == 429
    assert _error(third) == "rate_limited"


def test_document_retry_shares_the_pdf_limit(public: dict[str, object], bare_seed: None) -> None:
    public["PDF_PER_MINUTE"] = 2
    browser = _browser()
    _login(browser)
    with use_clock(FixedClock(now().replace(second=5))):
        for _ in range(2):
            assert (
                browser.post(
                    "/kit/documents/documents/none/retry", {}, content_type=JSON
                ).status_code
                != 429
            )
        assert (
            browser.post("/kit/documents/documents/none/retry", {}, content_type=JSON).status_code
            == 429
        )
        # 견적서 렌더링과 같은 한도를 나눠 쓴다.
        assert browser.post("/api/bookings/999999/quote", {}, content_type=JSON).status_code == 429


# --- 가짜 저장소 바이트(프로세스 메모리) ---
def _fake_bytes() -> None:
    STORE.clear()


def test_orphan_fake_bytes_are_reclaimed_by_the_app_process(
    public: dict[str, object], bare_seed: None
) -> None:
    _fake_bytes()
    browser = _browser()
    _login(browser)
    begun = _begin(browser, 10)
    assert begun.status_code == 201
    stored = StoredFile._base_manager.get()  # check_tenancy: allow
    backend = FakeStorage()
    backend.write(stored.incoming_key, b"live-bytes")
    backend.write("gone/tenant/orphan", b"orphan-bytes")

    assert memory.reclaim() == 1
    assert backend.read(stored.incoming_key) == b"live-bytes"
    assert backend.read("gone/tenant/orphan") is None

    # 워커가 초기화로 파일 행을 지우면, 앱 프로세스의 바이트도 다음 정리에서 사라진다.
    StoredFile._base_manager.all()._raw_delete(StoredFile._base_manager.db)  # check_tenancy: allow
    assert memory.reclaim() == 1
    assert not STORE


def test_the_app_reclaims_orphan_bytes_while_serving_requests(public: dict[str, object]) -> None:
    _fake_bytes()
    backend = FakeStorage()
    backend.write("gone/tenant/orphan", b"orphan-bytes")
    memory.forget_last_run()
    assert _browser().get("/healthz").status_code == 200
    assert backend.read("gone/tenant/orphan") is None


def test_uploads_are_refused_when_the_fake_store_is_full(
    public: dict[str, object], bare_seed: None
) -> None:
    _fake_bytes()
    public["MAX_STORE_BYTES"] = 100
    browser = _browser()
    _login(browser)
    assert _begin(browser, 10).status_code == 201
    stored = StoredFile._base_manager.get()  # check_tenancy: allow
    FakeStorage().write(stored.incoming_key, b"x" * 100)
    full = _begin(browser, 10)
    assert full.status_code == 503
    assert _error(full) == "demo_full"
    put = browser.put(
        f"/kit/storage/o/{stored.incoming_key}", data=b"y", content_type="application/pdf"
    )
    assert put.status_code == 503
    _fake_bytes()


# --- 매일 초기화 ---
def _seed_without_extras(patch: pytest.MonkeyPatch) -> None:
    """지워질 시드(처음·방문자 둘)는 예약·학생만 두고 사용량·상품·요약·AI 규칙 실행을 건너뛴다.

    시드 하나가 CPU 0.1초라 네 번이면 시험 본문 CPU 한도 곁이다. 초기화 뒤 시드는 통째로 돈다."""
    from booking import automation
    from booking.management.commands import demo_seed

    from sandcorp_kit.ai import rules

    for name in ("_seed_catalog", "_seed_summary", "_seed_usage"):
        patch.setattr(demo_seed, name, lambda *a, **k: None)
    patch.setattr(automation, "fire_unpaid", lambda *a, **k: None)
    patch.setattr(rules, "process_due", lambda *a, **k: None)


def test_daily_reset_leaves_the_seed_and_no_visitor_data(
    public: dict[str, object], monkeypatch: pytest.MonkeyPatch
) -> None:
    alice, bob = _browser("10.0.0.1"), _browser("10.0.0.2")
    with monkeypatch.context() as light:
        _seed_without_extras(light)
        call_command("demo_seed", password=PASSWORD)
        _login(alice)
        _login(bob, "owner")
        for client in (alice, bob):
            first = _bookings(client)[0]
            assert (
                client.patch(
                    f"/api/bookings/{first['id']}", {"memo": "방문자 입력"}, content_type=JSON
                ).status_code
                == 200
            )
        hanbit = Tenant.objects.get(slug="hanbit")
        with with_tenant(hanbit):
            Student.objects.create(name="방문자가 만든 학생", phone="010-0000-9999")
        assert Student._base_manager.count() == 7 * 3 + 1  # check_tenancy: allow

    reset.reset_all()

    assert VisitorTenant.objects.count() == 0
    assert list(Tenant.objects.values_list("slug", flat=True)) == ["hanbit"]
    assert Counter.objects.count() == 0
    with with_tenant(Tenant.objects.get(slug="hanbit")):
        assert Student.objects.count() == 7
        assert Booking.objects.count() == 7
        assert not Booking.objects.filter(memo="방문자 입력").exists()
        assert not Student.objects.filter(name="방문자가 만든 학생").exists()
    assert Booking._base_manager.count() == 7  # check_tenancy: allow
    # 로그인 세션도 비워져 다시 로그인해야 한다.
    assert alice.get("/kit/perm/me/").status_code in DENIED


def test_reset_keeps_tenants_outside_visitors_and_seed(public: dict[str, object]) -> None:
    from booking.management.commands.demo_seed import seed

    call_command("demo_seed", password=PASSWORD)
    seed("other-shop", "다른 학원", PASSWORD)
    other = Tenant.objects.get(slug="other-shop")
    assert Student._base_manager.filter(tenant=other).count() == 7  # check_tenancy: allow

    reset.reset_all()

    assert Tenant.objects.filter(slug="other-shop").exists()
    assert Student._base_manager.filter(tenant=other).count() == 7  # check_tenancy: allow
    assert Booking._base_manager.filter(tenant=other).count() == 7  # check_tenancy: allow


def test_reset_discards_stored_files_too(public: dict[str, object], bare_seed: None) -> None:
    browser = _browser()
    _login(browser)
    assert _begin(browser, 10).status_code == 201
    assert StoredFile._base_manager.count() == 1  # check_tenancy: allow
    reset.reset_all()
    assert not StoredFile._base_manager.exists()  # check_tenancy: allow


def test_reset_job_is_a_global_04_kst_job(public: dict[str, object]) -> None:
    job = registry.get("demo.public.reset")
    assert job is not None
    assert job.scope == "global"
    assert job.cron_text == "0 4 * * *"
    assert str(job.cron.tz) == "Asia/Seoul"


def test_reset_job_does_nothing_outside_public_mode(settings: Any) -> None:
    from public.jobs import daily_reset

    call_command("demo_seed", password=PASSWORD)
    assert daily_reset(None) == "skipped=not_public"  # type: ignore[arg-type]
    assert Student._base_manager.count() == 7  # check_tenancy: allow


# --- 공개 compose 설정이 데모 점검(kit_check --demo)을 통과한다 ---
def _up(*parts: str) -> Path:
    """이 파일의 위쪽 폴더 중 `parts` 가 있는 첫 곳(저장소와 납품 묶음의 폴더 깊이가 다르다)."""
    for parent in Path(__file__).resolve().parents:
        if parent.joinpath(*parts).exists():
            return parent.joinpath(*parts)
    return Path(__file__).resolve().parent / "없음" / Path(*parts)


OPS = _up("ops", "django")
SETTINGS = _up("config", "settings.py")


def _compose_block(text: str, header: str) -> dict[str, str]:
    """`header:` 아래 들여쓴 `KEY: value` 줄들(다음 같은/얕은 들여쓰기 전까지)."""
    lines = text.splitlines()
    start = next(i for i, line in enumerate(lines) if line.strip().startswith(header))
    base = len(lines[start]) - len(lines[start].lstrip())
    found: dict[str, str] = {}
    for line in lines[start + 1 :]:
        if line.strip() and not line.strip().startswith("#"):
            if len(line) - len(line.lstrip()) <= base:
                break
            key, _, value = line.strip().partition(":")
            value = value.strip().strip('"')
            found[key] = re.sub(r"\$\{[A-Z_]+:-([^}]*)\}", r"\1", value)
    return found


@pytest.mark.skipif(not (OPS / "compose.public.yml").is_file(), reason="ops/ 가 없는 묶음")
def test_the_public_compose_environment_passes_the_demo_adapter_and_key_check(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from sandcorp_kit.core import deploy

    base = _compose_block((OPS / "compose.yml").read_text(encoding="utf-8"), "environment: &env")
    public = _compose_block((OPS / "compose.public.yml").read_text(encoding="utf-8"), "x-public:")
    # `.env` 에는 운영처럼 실제 키·비밀이 있다 — compose 의 `environment` 가 `env_file` 을 덮는다.
    dotenv = {
        "DJANGO_SECRET_KEY": "s" * 50,
        "KIT_ENCRYPTION_KEYS": "k1:" + "A" * 43,
        "KIT_BLIND_INDEX_KEY": "b1:" + "A" * 43,
    }
    env = {**dotenv, **base, **public}
    for name in ("KIT_ENCRYPTION_KEYS", "KIT_BLIND_INDEX_KEY", "KIT_STORAGE_ROOT"):
        monkeypatch.delenv(name, raising=False)
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    loaded = runpy.run_path(str(SETTINGS))

    from django.test import override_settings

    with override_settings(SANDCORP_KIT=loaded["SANDCORP_KIT"]):
        assert [f.message for f in deploy._demo_adapters()] == []
        assert [f.message for f in deploy._demo_ai_routes()] == []
        assert [f.message for f in deploy._demo_keys()] == []
        assert loaded["SANDCORP_KIT"]["DEMO_MODE"] is True


def test_reclaim_runs_on_the_first_request_even_right_after_boot(
    public: dict[str, object], monkeypatch: pytest.MonkeyPatch
) -> None:
    """단조 시계는 부팅 뒤 초 단위다 — 러너가 막 뜬 때(60초 안)에도 「아직 돈 적 없음」이면 돈다
    (#192, 무작위 순서로 이 시험이 일찍 돌아 드러났다)."""
    _fake_bytes()
    FakeStorage().write("gone/tenant/orphan", b"orphan-bytes")
    memory.forget_last_run()
    monkeypatch.setattr(time, "monotonic", lambda: 5.0)

    assert _browser().get("/healthz").status_code == 200
    assert FakeStorage().read("gone/tenant/orphan") is None


def test_seed_version_is_stable_and_follows_the_seed_code_and_the_day_basis(
    public: dict[str, object], monkeypatch: pytest.MonkeyPatch
) -> None:
    from public import seedstamp

    today = seedstamp.current()
    assert today == seedstamp.current() and today.endswith("-today")
    monkeypatch.setenv("DEMO_NOW", "2026-11-28T18:00:00+09:00")
    fixed = seedstamp.current()
    assert fixed.endswith("-fixed") and fixed.split("-")[0] == today.split("-")[0]


def test_stale_seed_version_resets_exactly_once(public: dict[str, object], bare_seed: None) -> None:
    from io import StringIO

    from public import seedstamp
    from public.models import SeedStamp

    def run() -> str:
        out = StringIO()
        call_command("demo_reset", "--if-stale", stdout=out)
        return out.getvalue().strip()

    assert seedstamp.recorded() is None
    assert run() == "seed_version=reset"  # 판이 없던 DB(옛 배포) → 한 번 초기화
    assert seedstamp.recorded() == seedstamp.current()
    assert run() == "seed_version=current"  # 같은 판 → 지우지 않는다
    SeedStamp.objects.update(version="old-fixed")  # 새 이미지가 올라온 것처럼
    assert run() == "seed_version=reset"
    assert run() == "seed_version=current"
    assert SeedStamp.objects.count() == 1
