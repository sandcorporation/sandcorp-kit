"""운영 설정 — 읽기(M0.2 ④ 「스냅숏」, spec/modules/core.md 「운영 설정 → 읽기」). 입구: `get()`·
`GET /kit/ops/settings`·`kit_ops list`. 범위 연결: `TenantMiddleware`·워커·`kit_jobs` 하위 실행·
관리 명령."""

import asyncio
import contextvars
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from io import StringIO
from typing import cast
from uuid import uuid4

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection, transaction
from django.http import HttpRequest, HttpResponse
from django.http.response import HttpResponseBase
from django.test import Client, RequestFactory
from django.test.utils import CaptureQueriesContext
from django.urls import URLPattern
from ninja import NinjaAPI

from sandcorp_kit.core import ops, outbox, worker
from sandcorp_kit.core.api import PrincipalOf
from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.commands import KitCommand
from sandcorp_kit.core.context import current_tenant, with_tenant
from sandcorp_kit.core.errors import NotFound
from sandcorp_kit.core.ext.testing import for_this_test
from sandcorp_kit.core.http import ops_router
from sandcorp_kit.core.middleware import TenantMiddleware
from sandcorp_kit.core.models import OpsSettings, Outbox, Tenant
from sandcorp_kit.core.principal import Principal
from sandcorp_kit.jobs import registry
from sandcorp_kit.jobs.registry import JobContext, periodic
from sandcorp_kit.perm.models import Role
from tests.kit_testapp.ops import FEE, LIMIT, MAINTENANCE, WINDOW
from tests.people import login, member

URL = "/kit/ops/settings"
SLOT = datetime(2026, 3, 1, 17, 0, tzinfo=UTC)


def _ops_view(principal_of: PrincipalOf) -> Callable[[HttpRequest], HttpResponseBase]:
    """`kit/ops/settings` 뷰 하나 — `install` 하지 않아 연산이 올린 오류가 그대로 나온다."""
    api = NinjaAPI(urls_namespace=f"ops-direct-{uuid4().hex}")
    api.add_router("kit/ops/", ops_router(principal_of))
    found = next(p for p in api.urls[0] if getattr(p, "name", "") == "kit-ops-settings")
    return cast(Callable[[HttpRequest], HttpResponseBase], cast(URLPattern, found).callback)


@pytest.fixture
def hanbit(db: None) -> Tenant:
    return Tenant.objects.create(slug="hanbit", name="한빛")


@pytest.fixture
def dasan(db: None) -> Tenant:
    return Tenant.objects.create(slug="dasan", name="다산")


def _set(values: dict[str, object], tenant: Tenant | None) -> None:
    ops.update_ops_settings(
        ops.system_principal("cli:test", "cli"),
        values,
        tenant=tenant,
        reason="시험",
        entry=ops.trusted_entry("cli"),
    )


def _ops_selects(queries: CaptureQueriesContext) -> int:
    return sum(
        1
        for q in queries.captured_queries
        if q["sql"].lstrip().upper().startswith("SELECT") and "kit_core_opssettings" in q["sql"]
    )


# --- get(): 값·출처 ---


def test_get_falls_back_tenant_then_global_then_default(hanbit: Tenant, dasan: Tenant) -> None:
    _set({"testapp.limit": 30, "testapp.maintenance": True}, None)
    _set({"testapp.limit": 7, "testapp.fee_bps": "2.25"}, hanbit)
    with with_tenant(hanbit):
        assert LIMIT.get() == 7
        assert FEE.get() == Decimal("2.25")
        assert WINDOW.get() == timedelta(minutes=30)  # 선언 기본값 — Duration → timedelta
        assert MAINTENANCE.get() is True  # 전역 전용 키
    with with_tenant(dasan):
        assert LIMIT.get() == 30  # 테넌트 값 없음 → 전역 값
        assert FEE.get() == Decimal("1.50")
    assert LIMIT.resolve(str(hanbit.pk)) == ops.Resolved(7, 7, "tenant")
    assert LIMIT.resolve(None) == ops.Resolved(30, 30, "global")
    assert WINDOW.resolve(None) == ops.Resolved(timedelta(minutes=30), 1800, "default")


def test_stored_value_outside_declaration_falls_to_next_step(
    hanbit: Tenant, caplog: pytest.LogCaptureFixture
) -> None:
    """선언이 좁아져 범위 밖이 된 저장 값은 다음 단계로 넘어가고 운영 로그를 남긴다."""
    OpsSettings.objects.filter(scope_key="*").update(values={"testapp.limit": 30})
    OpsSettings.objects.create(
        scope_key=str(hanbit.pk), tenant=hanbit, values={"testapp.limit": 500}
    )
    with with_tenant(hanbit), caplog.at_level("WARNING", logger="sandcorp_kit.ops"):
        assert LIMIT.get() == 30
    assert "testapp.limit" in caplog.text
    OpsSettings.objects.filter(scope_key="*").update(values={"testapp.limit": "x"})
    with with_tenant(hanbit):
        assert LIMIT.get() == 10  # 둘 다 틀림 → 선언 기본값


def _forget_cached_columns() -> None:
    for field in OpsSettings._meta.concrete_fields:
        field.__dict__.pop("cached_col", None)


def test_get_before_migration_is_default_and_logs(
    hanbit: Tenant,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    request: pytest.FixtureRequest,
) -> None:
    """표가 없으면(마이그레이션 전) 선언 기본값 + 운영 로그. 바깥 트랜잭션은 깨지지 않는다."""
    # 열의 `cached_col` 은 표 이름을 품는다 — 바꾼 표 이름이 시험 뒤에도 남지 않게 앞뒤로 비운다
    # (무작위 순서에서 이 시험이 먼저 돌면 뒤 시험이 「없는 표」 별칭으로 깨졌다, #192).
    _forget_cached_columns()
    monkeypatch.setattr(OpsSettings._meta, "db_table", "kit_core_opssettings_missing")
    request.addfinalizer(_forget_cached_columns)
    with transaction.atomic(), with_tenant(hanbit):
        with caplog.at_level("WARNING", logger="sandcorp_kit.ops"):
            assert LIMIT.get() == 10
        assert Tenant.objects.filter(pk=hanbit.pk).exists()  # 트랜잭션이 살아 있다
    assert "마이그레이션 전" in caplog.text


# --- 스냅숏: 쿼리 수 ---


def test_ten_gets_in_scope_are_one_select(hanbit: Tenant) -> None:
    _set({"testapp.limit": 7}, hanbit)
    with ops.ops_scope(), with_tenant(hanbit), CaptureQueriesContext(connection) as queries:
        values = [LIMIT.get() for _ in range(5)] + [FEE.get() for _ in range(5)]
        assert MAINTENANCE.get() is False
    assert values[0] == 7 and values[5] == Decimal("1.50")
    assert _ops_selects(queries) == 1


def test_outside_scope_every_get_reads(hanbit: Tenant) -> None:
    with with_tenant(hanbit), CaptureQueriesContext(connection) as queries:
        LIMIT.get()
        LIMIT.get()
    assert _ops_selects(queries) == 2


def test_tenant_loop_reads_once_per_tenant_and_never_reuses(hanbit: Tenant, dasan: Tenant) -> None:
    _set({"testapp.limit": 7}, hanbit)
    _set({"testapp.limit": 3}, dasan)
    seen: list[tuple[str, int]] = []
    with ops.ops_scope(), CaptureQueriesContext(connection) as queries:
        for _ in range(2):
            for tenant in (hanbit, dasan):
                with with_tenant(tenant):
                    seen += [(tenant.slug, LIMIT.get()) for _ in range(3)]
    assert sorted(set(seen)) == [("dasan", 3), ("hanbit", 7)]
    assert _ops_selects(queries) == 2


def test_next_scope_takes_new_snapshot(hanbit: Tenant) -> None:
    with with_tenant(hanbit):
        with ops.ops_scope():
            assert LIMIT.get() == 10
        _set({"testapp.limit": 8}, hanbit)
        with ops.ops_scope(), CaptureQueriesContext(connection) as queries:
            assert [LIMIT.get(), LIMIT.get()] == [8, 8]
    assert _ops_selects(queries) == 1


# --- 쓰기 뒤: 스냅숏 전체 버림 ---


def test_write_in_scope_drops_whole_snapshot_and_commit_shows_new(
    hanbit: Tenant, dasan: Tenant
) -> None:
    with ops.ops_scope():
        with with_tenant(dasan):
            assert LIMIT.get() == 10  # 다산 스냅숏(전역 fallback)
        _set({"testapp.limit": 40}, None)  # 전역 값 변경 → 모든 테넌트 fallback
        with with_tenant(dasan), CaptureQueriesContext(connection) as queries:
            assert [LIMIT.get(), LIMIT.get()] == [40, 40]
        with with_tenant(hanbit):
            assert LIMIT.get() == 40
    assert _ops_selects(queries) == 2  # 범위가 끝날 때까지 get() 마다 DB


def test_outer_rollback_shows_old_value(hanbit: Tenant) -> None:
    with ops.ops_scope(), with_tenant(hanbit):
        assert LIMIT.get() == 10
        with pytest.raises(RuntimeError), transaction.atomic():
            _set({"testapp.limit": 5}, hanbit)
            assert LIMIT.get() == 5
            raise RuntimeError("바깥 롤백")
        assert LIMIT.get() == 10


def test_nested_inner_write_makes_outer_read_db(hanbit: Tenant) -> None:
    with ops.ops_scope(), with_tenant(hanbit):
        assert LIMIT.get() == 10
        with ops.ops_scope():
            _set({"testapp.limit": 6}, hanbit)
        with CaptureQueriesContext(connection) as queries:
            assert LIMIT.get() == 6
            assert LIMIT.get() == 6
    assert _ops_selects(queries) == 2


def test_child_task_shares_scope_and_its_write_reaches_parent(hanbit: Tenant) -> None:
    """자식 task 는 ContextVar 복사로 같은 범위 객체를 본다 — 자식의 쓰기가 부모 범위에도 닿는다."""
    with ops.ops_scope(), with_tenant(hanbit):
        assert LIMIT.get() == 10
        contextvars.copy_context().run(_set, {"testapp.limit": 4}, hanbit)
        assert LIMIT.get() == 4

        # 자식이 연 범위 안의 쓰기도 부모에 전해진다
        def child() -> None:
            with ops.ops_scope():
                _set({"testapp.limit": 2}, hanbit)

        contextvars.copy_context().run(child)
        assert LIMIT.get() == 2


def test_asyncio_child_task_sees_parent_scope_and_its_own_scope_does_not_leak() -> None:
    async def main() -> tuple[bool, bool]:
        async def child(parent: object) -> bool:
            shared = ops._scope.get() is parent
            with ops.ops_scope():
                await asyncio.sleep(0)
            return shared

        with ops.ops_scope():
            parent = ops._scope.get()
            shared = await asyncio.create_task(child(parent))
            return shared, ops._scope.get() is parent

    assert asyncio.run(main()) == (True, True)
    assert ops._scope.get() is None


# --- 범위 연결 ---


def test_tenant_middleware_opens_scope_per_request(hanbit: Tenant) -> None:
    scopes: list[object] = []

    def view(request: HttpRequest) -> HttpResponse:
        scopes.append(ops._scope.get())
        return HttpResponse("ok")

    middleware = TenantMiddleware(view)
    factory = RequestFactory()
    for _ in range(2):
        request = factory.get("/", headers={"X-Tenant": "hanbit"})
        request.session = {}  # type: ignore[assignment]  # 세션 주체 없음
        assert middleware(request).status_code == 200
    assert all(s is not None for s in scopes) and scopes[0] is not scopes[1]
    assert ops._scope.get() is None


def test_kit_command_opens_scope_per_command(db: None) -> None:
    scopes: list[object] = []

    class Probe(KitCommand):
        def handle(self, *args: object, **options: object) -> None:
            scopes.append(ops._scope.get())

    for _ in range(2):
        call_command(Probe())
    assert all(s is not None for s in scopes) and scopes[0] is not scopes[1]


@pytest.fixture
def probe_topic() -> Iterator[list[tuple[str, int, object]]]:
    seen: list[tuple[str, int, object]] = []

    def send(row: Outbox) -> None:
        seen.append((current_tenant().slug, LIMIT.get(), ops._scope.get()))

    for_this_test(outbox.HANDLERS.override({"t.ops_probe": outbox.FunctionHandler(send)}))
    yield seen


def test_worker_opens_scope_per_outbox_row(
    hanbit: Tenant, dasan: Tenant, probe_topic: list[tuple[str, int, object]]
) -> None:
    _set({"testapp.limit": 7}, hanbit)
    for tenant in (hanbit, dasan):
        with with_tenant(tenant):
            outbox.enqueue("t.ops_probe", {}, idempotency_key=tenant.slug)
    worker.run_once("w1")
    assert sorted((slug, limit) for slug, limit, _ in probe_topic) == [
        ("dasan", 10),
        ("hanbit", 7),
    ]
    first, second = (scope for _, _, scope in probe_topic)
    assert first is not None and second is not None and first is not second


def test_kit_jobs_tenant_sub_runs_each_open_scope(
    hanbit: Tenant, dasan: Tenant, monkeypatch: pytest.MonkeyPatch
) -> None:
    for_this_test(registry.JOBS.override({}, clear=True))
    _set({"testapp.limit": 7}, hanbit)
    seen: list[tuple[str, int, object]] = []

    def body(run: JobContext) -> str:
        assert run.tenant is not None
        seen.append((run.tenant.slug, LIMIT.get(), ops._scope.get()))
        return "ok"

    periodic("t.ops_job")(body)
    with use_clock(FixedClock(SLOT)):
        for _ in range(3):
            worker.run_once("w1")
    assert sorted((slug, limit) for slug, limit, _ in seen) == [("dasan", 10), ("hanbit", 7)]
    assert len({id(scope) for _, _, scope in seen}) == 2
    assert all(scope is not None for _, _, scope in seen)


# --- GET /kit/ops/settings ---


def _rows(body: dict[str, object]) -> dict[str, dict[str, object]]:
    settings = body["settings"]
    assert isinstance(settings, list)
    return {row["name"]: row for row in settings}


def test_get_lists_values_sources_and_kinds(hanbit: Tenant) -> None:
    _set({"testapp.limit": 30}, None)
    _set({"testapp.fee_bps": "2.25"}, hanbit)
    client = login(member(hanbit, "owner", "owner"))
    response = client.get(URL, headers={"X-Tenant": "hanbit"})
    assert response.status_code == 200, response.content
    body = response.json()
    assert body["tenant"] == "hanbit"
    rows = _rows(body)
    assert rows["testapp.limit"] == {
        "name": "testapp.limit",
        "label": "한도",
        "scope": "tenant",
        "kind": {"type": "int", "min": 0, "max": 100},
        "value": 30,
        "source": "global",
        "hidden": False,
    }
    assert (rows["testapp.fee_bps"]["value"], rows["testapp.fee_bps"]["source"]) == (
        "2.25",
        "tenant",
    )
    assert (rows["testapp.window"]["value"], rows["testapp.window"]["source"]) == (1800, "default")
    assert list(rows) == sorted(rows)


def test_get_hides_read_scope_value_without_that_scope(hanbit: Tenant) -> None:
    _set({"testapp.hidden": 5}, hanbit)
    Role.objects.create(tenant=hanbit, key="plain", name="일반", scopes=["kit_settings.update"])
    Role.objects.create(tenant=hanbit, key="auditor", name="감사", scopes=["audit.read"])
    plain = _rows(
        login(member(hanbit, "plain", "plain")).get(URL, headers={"X-Tenant": "hanbit"}).json()
    )
    assert plain["testapp.hidden"]["value"] is None
    assert plain["testapp.hidden"]["source"] is None
    assert plain["testapp.hidden"]["hidden"] is True
    assert plain["testapp.hidden"]["kind"] == {
        "type": "int",
        "min": 0,
        "max": 9,
    }  # 이름·형식은 보인다
    auditor = login(member(hanbit, "auditor", "auditor"))
    shown = _rows(auditor.get(URL, headers={"X-Tenant": "hanbit"}).json())
    assert (shown["testapp.hidden"]["value"], shown["testapp.hidden"]["hidden"]) == (5, False)


def test_get_refusals(hanbit: Tenant, dasan: Tenant) -> None:
    anonymous = Client().get(URL, headers={"X-Tenant": "hanbit"})
    assert (anonymous.status_code, anonymous.json()["error"]) == (401, "unauthenticated")
    other = login(member(dasan, "other", "owner")).get(URL, headers={"X-Tenant": "hanbit"})
    assert other.status_code == 403  # 미들웨어가 다른 테넌트 회원을 막는다
    assert "settings" not in other.json()
    # 미들웨어를 지나도(주체 함수가 다른 테넌트 주체를 준다) 뷰가 404 로 막는다
    stranger = Principal(iss="t", sub="x", kind="user", via="api", tenant_id=dasan.pk)
    view = _ops_view(lambda request: stranger)
    with with_tenant(hanbit), pytest.raises(NotFound):
        view(RequestFactory().get(URL))


# --- kit_ops list ---


def test_kit_ops_list_tenant_and_global(hanbit: Tenant) -> None:
    _set({"testapp.limit": 30}, None)
    _set({"testapp.limit": 7, "testapp.hidden": 5}, hanbit)
    out = StringIO()
    call_command("kit_ops", "list", tenant="hanbit", stdout=out)
    lines = out.getvalue().splitlines()
    assert "hanbit testapp.limit=7 (tenant)" in lines
    assert "hanbit testapp.hidden=5 (tenant)" in lines  # 운영자 셸은 숨기지 않는다
    assert 'hanbit testapp.fee_bps="1.50" (default)' in lines
    out = StringIO()
    call_command("kit_ops", "list", is_global=True, stdout=out)
    assert "* testapp.limit=30 (global)" in out.getvalue().splitlines()


def test_kit_ops_list_refusals(hanbit: Tenant) -> None:
    with pytest.raises(CommandError):
        call_command("kit_ops", "list", tenant="nowhere")
    with pytest.raises(CommandError):
        call_command("kit_ops", "list", "testapp.limit=1")
    with pytest.raises(CommandError):
        call_command("kit_ops", "set", "testapp.limit=1", reason="r")  # 범위 없음
