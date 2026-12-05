"""운영 설정 — 저장·쓰기(M0.2 ④, spec/modules/core.md 「운영 설정」). 입구: PATCH·`kit_ops set`·
관리 화면·데이터 마이그레이션. 읽기는 `test_core_ops_read.py`."""

import json
import threading
from collections.abc import Callable, Iterator
from datetime import timedelta
from io import StringIO
from typing import cast
from uuid import uuid4

import pytest
from django.contrib import admin
from django.contrib.auth.models import User
from django.core.exceptions import PermissionDenied
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import IntegrityError, OperationalError, connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.db.models import Model, QuerySet
from django.http import HttpRequest
from django.http.response import HttpResponseBase
from django.test import Client, RequestFactory
from django.urls import URLPattern
from ninja import NinjaAPI

from sandcorp_kit.audit.models import AuditEvent
from sandcorp_kit.core import ops
from sandcorp_kit.core.admin import OpsSettingsAdmin, ReadOnlyAdmin
from sandcorp_kit.core.api import PrincipalOf
from sandcorp_kit.core.checks import check_ops_settings_migrated, state_admin_problems
from sandcorp_kit.core.errors import KitConfigError, NotPermitted, Transient
from sandcorp_kit.core.http import ops_router
from sandcorp_kit.core.integrity import constraint_name, deadlock_as_transient, is_violation
from sandcorp_kit.core.models import Membership, OpsSettingChange, OpsSettings, Tenant
from sandcorp_kit.core.principal import SESSION_ISSUER, Principal
from sandcorp_kit.core.signals import kit_ops_setting_changed
from sandcorp_kit.perm.effective import membership_scopes
from sandcorp_kit.perm.models import Role
from tests.migration_helpers import restore, rollback
from tests.people import login, member

URL = "/kit/ops/settings"
HANBIT = {"X-Tenant": "hanbit"}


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


def _user(m: Membership, *, via: str = "web") -> Principal:
    return Principal(
        iss=SESSION_ISSUER,
        sub=str(m.user_id),
        kind="user",
        via=via,  # type: ignore[arg-type]  # 시험이 고르는 진입점
        user_id=str(m.user_id),
        tenant_id=m.tenant_id,
        membership_id=m.pk,
        scopes=membership_scopes(m.pk),
    )


def _patch(client: Client, body: object) -> tuple[int, dict[str, object]]:
    response = client.patch(URL, json.dumps(body), "application/json", headers=HANBIT)
    return response.status_code, response.json()


def _values(scope_key: str) -> dict[str, object]:
    row = OpsSettings.objects.filter(scope_key=scope_key).first()
    return {} if row is None else dict(row.values)


def _history() -> list[tuple[str, str, object, object, str]]:
    return [
        (c.scope_key, c.name, c.before, c.after, c.via)
        for c in OpsSettingChange.objects.order_by("id")
    ]


# --- 선언 ---


def test_declarations_are_collected_at_app_load() -> None:
    assert ops.OPS["booking.cancel_deadline_hours"].default == 24
    assert ops.OPS["testapp.window"].default == 1800  # Duration 저장 모양은 초


@pytest.mark.parametrize(
    ("name", "kind", "default"),
    [
        ("Bad.Name", ops.Int(0, 1), 0),  # 소문자 `<모듈>.<…>`
        ("nomodule", ops.Int(0, 1), 0),
        ("testapp.limit", ops.Int(0, 1), 0),  # 겹침
        ("testapp.api_token", ops.Text(10), ""),  # 비밀
        ("x.solapi_key", ops.Text(10), ""),  # 비밀 — `_key` 꼬리
        ("x.apikey", ops.Text(10), ""),
        ("x.client_secret_value", ops.Text(10), ""),
        ("x.smtp_pwd", ops.Text(10), ""),
        ("x.signing_keys", ops.Text(10), ""),
        ("testapp.other", ops.Int(0, 1), 5),  # 기본값 범위 밖
    ],
)
def test_bad_declaration_is_config_error(
    name: str, kind: ops.Kind[object], default: object
) -> None:
    with pytest.raises(KitConfigError):
        ops.ops_setting(name, kind, default=default, scope="tenant", label="x")
    assert name not in ops.OPS or name == "testapp.limit"


@pytest.mark.parametrize(
    ("kind", "good", "stored", "bad"),
    [
        (ops.Int(0, 10), 10, 10, [11, True, "3"]),
        (ops.Decimal(0, "9.99", 2), "1.5", "1.50", ["10", "1.234", "x", 1.5]),
        (ops.Bool(), False, False, [0, "false"]),
        (ops.Choice(("a", "b")), "b", "b", ["c", 1]),
        (ops.Text(3), "abc", "abc", ["abcd", 3]),
        (ops.Duration(timedelta(0), timedelta(hours=1)), 60, 60, [3601, -1, 1.5]),
    ],
)
def test_kinds_clean(
    kind: ops.Kind[object], good: object, stored: object, bad: list[object]
) -> None:
    assert kind.clean(good) == stored
    for value in bad:
        with pytest.raises(ValueError):
            kind.clean(value)


# --- PATCH /kit/ops/settings (사람 줄) ---


def test_owner_patch_writes_tenant_value_history_audit_signal(hanbit: Tenant) -> None:
    owner = member(hanbit, "owner", "owner")
    sent: list[dict[str, object]] = []

    def listen(**kwargs: object) -> None:
        sent.append(kwargs)

    kit_ops_setting_changed.connect(listen)
    try:
        status, body = _patch(
            login(owner),
            {"values": {"testapp.limit": 30, "testapp.fee_bps": "2.5"}, "reason": "봄 학기"},
        )
    finally:
        kit_ops_setting_changed.disconnect(listen)
    assert status == 200, body
    assert body == {
        "tenant": "hanbit",
        "version": 1,
        "values": {"testapp.fee_bps": "2.50", "testapp.limit": 30},
    }
    assert _values(hanbit.pk) == {"testapp.fee_bps": "2.50", "testapp.limit": 30}
    assert _history() == [
        (hanbit.pk, "testapp.fee_bps", None, "2.50", "web"),
        (hanbit.pk, "testapp.limit", None, 30, "web"),
    ]
    change = OpsSettingChange.objects.get(name="testapp.limit")
    assert (change.actor_user_id, change.reason) == (str(owner.user_id), "봄 학기")
    audit = AuditEvent.objects.get(action="core.ops_setting.update")  # 호출 하나에 감사 하나
    assert audit.changes == {"testapp.fee_bps": [None, "2.50"], "testapp.limit": [None, 30]}
    assert audit.tenant_id == hanbit.pk
    assert len(sent) == 1 and sent[0]["tenant_id"] == hanbit.pk
    # 두 번째 쓰기는 있는 행을 잠근다
    status, body = _patch(login(owner), {"values": {"testapp.limit": 31}})
    assert (status, body["version"]) == (200, 2)
    assert _history()[-1] == (hanbit.pk, "testapp.limit", 30, 31, "web")


def test_viewer_without_scope_is_403(hanbit: Tenant) -> None:
    status, body = _patch(
        login(member(hanbit, "viewer", "viewer")), {"values": {"testapp.limit": 1}}
    )
    assert (status, body["error"]) == (403, "insufficient_scope")
    assert _history() == []


def test_read_scope_value_needs_that_scope_too(hanbit: Tenant) -> None:
    Role.objects.create(tenant=hanbit, key="ops", name="운영", scopes=["kit_settings.update"])
    client = login(member(hanbit, "opsman", "ops"))
    assert _patch(client, {"values": {"testapp.limit": 1}})[0] == 200
    status, body = _patch(client, {"values": {"testapp.hidden": 2}})
    assert (status, body["error"]) == (403, "insufficient_scope")
    assert _values(hanbit.pk) == {"testapp.limit": 1}


def test_other_tenant_is_404(hanbit: Tenant, dasan: Tenant) -> None:
    client = login(member(hanbit, "owner", "owner"))
    status, body = _patch(client, {"values": {"testapp.limit": 1}, "tenant": "dasan"})
    assert (status, body["error"]) == (404, "not_found")
    status, body = _patch(client, {"values": {"testapp.limit": 1}, "tenant": "nowhere"})
    assert (status, body["error"]) == (404, "not_found")
    assert _history() == []


def test_human_global_write_is_403(hanbit: Tenant) -> None:
    client = login(member(hanbit, "owner", "owner"))
    status, body = _patch(client, {"values": {"testapp.maintenance": True}, "tenant": None})
    assert (status, body["error"]) == (403, "forbidden")
    assert _values("*") == {}


def test_global_only_key_with_tenant_is_rejected(hanbit: Tenant) -> None:
    client = login(member(hanbit, "owner", "owner"))
    status, body = _patch(client, {"values": {"testapp.maintenance": True}})
    assert (status, body["error"]) == (400, "invalid_args")
    assert body["fields"] == {"testapp.maintenance": ["global_only"]}


def test_unknown_or_out_of_range_changes_nothing(hanbit: Tenant) -> None:
    client = login(member(hanbit, "owner", "owner"))
    status, body = _patch(client, {"values": {"testapp.limit": 1, "nope.x": 1}})
    assert (status, body["error"], body["fields"]) == (
        400,
        "unknown_setting",
        {"nope.x": ["unknown_setting"]},
    )
    status, body = _patch(client, {"values": {"testapp.limit": 1, "testapp.mode": "z"}})
    assert (status, body["error"], body["fields"]) == (
        400,
        "invalid_args",
        {"testapp.mode": ["out_of_range"]},
    )
    assert _values(hanbit.pk) == {} and _history() == []


def test_perm_not_installed_is_501(hanbit: Tenant, monkeypatch: pytest.MonkeyPatch) -> None:
    client = login(member(hanbit, "owner", "owner"))
    monkeypatch.setattr(ops, "_perm_installed", lambda: False)
    status, body = _patch(client, {"values": {"testapp.limit": 1}})
    assert (status, body["error"], body["module"]) == (501, "feature_unavailable", "perm")
    # 관리 명령은 된다
    call_command(
        "kit_ops", "set", "testapp.limit=2", tenant="hanbit", reason="r", stdout=StringIO()
    )
    assert _values(hanbit.pk) == {"testapp.limit": 2}


# --- 주체 줄: AI·MCP·작업·system 흉내 ---


@pytest.mark.parametrize(
    ("kind", "via"),
    [("ai", "ai"), ("user", "mcp"), ("job", "job"), ("client", "api"), ("system", "cli")],
)
def test_non_human_without_trusted_entry_is_refused(hanbit: Tenant, kind: str, via: str) -> None:
    principal = Principal(
        iss="x",
        sub="x",
        kind=kind,  # type: ignore[arg-type]
        via=via,  # type: ignore[arg-type]
        tenant_id=hanbit.pk,
        scopes=frozenset({"*"}),
    )
    for tenant in (hanbit, None):
        with pytest.raises(NotPermitted):
            ops.update_ops_settings(principal, {"testapp.limit": 1}, tenant=tenant, reason="")
    assert _history() == []


def test_system_principal_in_http_view_is_refused(hanbit: Tenant) -> None:
    """`system` 주체 + `via=cli` 를 HTTP 뷰에서 흉내 — 뷰는 진입점 표지를 넘기지 않는다."""
    view = _ops_view(lambda request: ops.system_principal("cli:fake", "cli"))
    request = RequestFactory().patch(
        URL, json.dumps({"values": {"testapp.limit": 1}, "tenant": "hanbit"}), "application/json"
    )
    request._dont_enforce_csrf_checks = True  # type: ignore[attr-defined]
    with pytest.raises(NotPermitted):
        view(request)
    assert _history() == []


def test_job_body_with_system_principal_is_refused(hanbit: Tenant) -> None:
    """작업 본문이 `system` 주체로 돌아도 진입점 표지 없이는 못 쓴다."""
    principal = Principal(iss="kit:system", sub="job:x", kind="system", via="job")
    with pytest.raises(NotPermitted):
        ops.update_ops_settings(principal, {"testapp.maintenance": True}, tenant=None, reason="")


def test_trusted_entry_cannot_be_forged() -> None:
    with pytest.raises(TypeError):
        ops.TrustedEntry("cli", object())


# --- kit_ops set ---


def test_kit_ops_set_tenant_and_global(hanbit: Tenant) -> None:
    out = StringIO()
    call_command(
        "kit_ops",
        "set",
        "testapp.limit=7",
        'testapp.mode="b"',
        tenant="hanbit",
        reason="r",
        stdout=out,
    )
    call_command("kit_ops", "set", "testapp.maintenance=true", is_global=True, reason="점검")
    call_command("kit_ops", "set", "testapp.limit=50", is_global=True, reason="기본값")
    assert _values(hanbit.pk) == {"testapp.limit": 7, "testapp.mode": "b"}
    assert _values("*") == {"testapp.maintenance": True, "testapp.limit": 50}
    assert {(c.via, c.actor_sub) for c in OpsSettingChange.objects.all()} == {
        ("cli", "cli:kit_ops")
    }
    assert f"{hanbit.pk} testapp.limit=7 v1" in out.getvalue()


def test_kit_ops_set_refusals(hanbit: Tenant) -> None:
    with pytest.raises(CommandError):
        call_command("kit_ops", "set", "testapp.limit=7", tenant="nowhere", reason="r")
    with pytest.raises(CommandError):
        call_command("kit_ops", "set", "testapp.maintenance=true", tenant="hanbit", reason="r")
    with pytest.raises(CommandError):
        call_command("kit_ops", "set", "testapp.limit=999", is_global=True, reason="r")
    assert _history() == []


# --- 원자성·감사 ---


def test_audit_failure_rolls_back_everything(
    hanbit: Tenant, monkeypatch: pytest.MonkeyPatch
) -> None:
    owner = member(hanbit, "owner", "owner")

    def broken(*args: object, **kwargs: object) -> None:
        raise RuntimeError("감사 표가 깨졌다")

    monkeypatch.setattr("sandcorp_kit.audit.record.record_change", broken)
    with pytest.raises(RuntimeError):
        ops.update_ops_settings(_user(owner), {"testapp.limit": 3}, tenant=hanbit, reason="")
    assert _values(hanbit.pk) == {} and _history() == []


def test_without_audit_module_history_only(hanbit: Tenant, monkeypatch: pytest.MonkeyPatch) -> None:
    owner = member(hanbit, "owner", "owner")
    monkeypatch.setattr(ops, "_audit_installed", lambda: False)
    ops.update_ops_settings(_user(owner), {"testapp.limit": 3}, tenant=hanbit, reason="")
    assert len(_history()) == 1
    assert not AuditEvent.objects.filter(action="core.ops_setting.update").exists()


def test_outer_rollback_leaves_nothing(hanbit: Tenant) -> None:
    owner = member(hanbit, "owner", "owner")
    with pytest.raises(ZeroDivisionError), transaction.atomic():
        ops.update_ops_settings(_user(owner), {"testapp.limit": 3}, tenant=hanbit, reason="")
        1 / 0  # noqa: B018 — 바깥 롤백
    assert _values(hanbit.pk) == {} and _history() == []
    assert not AuditEvent.objects.filter(action="core.ops_setting.update").exists()


# --- 제약 이름 판정 ---


def _integrity(create: Iterator[None]) -> IntegrityError:
    with pytest.raises(IntegrityError) as caught, transaction.atomic():
        next(create)
    return caught.value


def test_constraint_name_picks_scope_key_only(hanbit: Tenant) -> None:
    def scope_dup() -> Iterator[None]:
        OpsSettings.objects.create(scope_key="*")
        yield

    def slug_dup() -> Iterator[None]:
        Tenant.objects.create(slug="hanbit", name="또")
        yield

    scope_error = _integrity(scope_dup())
    assert constraint_name(scope_error, OpsSettings) == ops.UNIQUE_SCOPE_KEY
    assert is_violation(scope_error, OpsSettings, ops.UNIQUE_SCOPE_KEY)
    assert not is_violation(_integrity(slug_dup()), OpsSettings, ops.UNIQUE_SCOPE_KEY)


def test_other_integrity_error_is_not_swallowed(
    hanbit: Tenant, monkeypatch: pytest.MonkeyPatch
) -> None:
    def slug_dup() -> Iterator[None]:
        Tenant.objects.create(slug="hanbit", name="또")
        yield

    other = _integrity(slug_dup())

    def bulk_create(self: QuerySet[Model], *args: object, **kwargs: object) -> None:
        raise other

    owner = member(hanbit, "owner", "owner")
    monkeypatch.setattr(QuerySet, "bulk_create", bulk_create)
    with pytest.raises(IntegrityError):
        ops.update_ops_settings(_user(owner), {"testapp.limit": 3}, tenant=hanbit, reason="")


def test_mysql_deadlock_becomes_transient() -> None:
    assert isinstance(deadlock_as_transient(OperationalError(1213, "Deadlock found")), Transient)
    assert deadlock_as_transient(OperationalError(2006, "gone away")) is None


# --- 경합(실제 DB) ---


@pytest.mark.skipif(connection.vendor == "sqlite", reason="경합 결과는 PostgreSQL·MySQL")
@pytest.mark.django_db(transaction=True)
def test_concurrent_first_tenant_writes_both_land() -> None:
    OpsSettings.objects.get_or_create(scope_key="*")  # 앞선 transaction 시험의 flush 가 지운다
    hanbit = Tenant.objects.create(slug="hanbit", name="한빛")
    gate = threading.Barrier(4)
    errors: list[BaseException] = []

    def write(n: int) -> None:
        try:
            principal = ops.system_principal(f"cli:t{n}", "cli")
            gate.wait(5)
            ops.update_ops_settings(
                principal,
                {"testapp.limit": n},
                tenant=hanbit,
                reason="",
                entry=ops.trusted_entry("cli"),
            )
        except BaseException as error:  # 스레드 밖으로 알린다
            errors.append(error)
        finally:
            connection.close()

    threads = [threading.Thread(target=write, args=(n,)) for n in range(1, 5)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(10)
    assert errors == []
    row = OpsSettings.objects.get(scope_key=hanbit.pk)
    assert row.version == 4
    assert OpsSettings.objects.count() == 2  # 전역 + 테넌트 하나
    assert OpsSettingChange.objects.count() == 4


@pytest.mark.skipif(connection.vendor != "mysql", reason="MySQL 유일 키 목록")
@pytest.mark.django_db
def test_mysql_unique_keys_are_exactly_two() -> None:
    with connection.cursor() as cursor:  # check_tenancy: allow — 시험
        cursor.execute(
            "SELECT DISTINCT INDEX_NAME FROM information_schema.STATISTICS "
            "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = %s AND NON_UNIQUE = 0",
            [OpsSettings._meta.db_table],
        )
        names = sorted(r[0] for r in cursor.fetchall())
    assert names == ["PRIMARY", ops.UNIQUE_SCOPE_KEY]


# --- 관리 화면 ---


def test_admin_post_is_refused(hanbit: Tenant) -> None:
    model_admin = OpsSettingsAdmin(OpsSettings, admin.AdminSite())
    row = OpsSettings.objects.get(scope_key="*")
    request = RequestFactory().post("/", {"values": '{"testapp.limit": 1}', "version": "9"})
    request.user = User.objects.create(username="root", is_staff=True, is_superuser=True)
    request._dont_enforce_csrf_checks = True  # type: ignore[attr-defined]  # CSRF 아닌 권한을 본다
    with pytest.raises(PermissionDenied):
        model_admin.changeform_view(request, str(row.pk))
    with pytest.raises(PermissionDenied):
        model_admin.add_view(request)
    assert OpsSettings.objects.get(scope_key="*").version == 0


def test_writable_admin_is_e121() -> None:
    site = admin.AdminSite()
    problems = state_admin_problems(
        {
            OpsSettings: admin.ModelAdmin(OpsSettings, site),
            OpsSettingChange: ReadOnlyAdmin(OpsSettingChange, site),
        }
    )
    assert [(p.id, "OpsSettings" in p.msg) for p in problems] == [("kit_core.E121", True)]


# --- 데이터 마이그레이션 ---


@pytest.mark.django_db
def test_migrate_values_uses_fixed_declaration() -> None:
    """옛 마이그레이션의 선언(0–1000)은 지금 선언(0–100)이 좁아져도 그대로 돈다."""
    state = MigrationExecutor(connection).loader.project_state(("kit_core", "0003_ops_settings"))
    ops.migrate_values(
        state.apps,
        {"testapp.limit": 500},
        reason="옛 기본값",
        declared={"testapp.limit": ops.Declared(ops.Int(0, 1000))},
    )
    assert _values("*") == {"testapp.limit": 500}
    assert _history() == [("*", "testapp.limit", None, 500, "migration")]
    with pytest.raises(KitConfigError):  # 고정 선언에 없는 이름
        ops.migrate_values(state.apps, {"x.y": 1}, reason="", declared={})


@pytest.mark.django_db
def test_migrate_values_tenant_slug_and_global_only() -> None:
    """`tenant_slug` 는 그 테넌트 행(없으면 만든다)에 쓰고, 전역 전용 이름은 테넌트에 못 쓴다."""
    state = MigrationExecutor(connection).loader.project_state(("kit_core", "0003_ops_settings"))
    hanbit = Tenant.objects.create(slug="hanbit", name="한빛")
    declared = {
        "testapp.limit": ops.Declared(ops.Int(0, 1000)),
        "testapp.mode": ops.Declared(ops.Text(10), scope="global"),
    }
    ops.migrate_values(
        state.apps, {"testapp.limit": 7}, tenant_slug="hanbit", reason="", declared=declared
    )
    ops.migrate_values(
        state.apps, {"testapp.limit": 8}, tenant_slug="hanbit", reason="", declared=declared
    )
    key = str(hanbit.pk)
    row = OpsSettings.objects.get(scope_key=key)
    assert (row.tenant_id, row.values, row.version) == (hanbit.pk, {"testapp.limit": 8}, 2)
    assert _values("*") == {}
    assert _history() == [
        (key, "testapp.limit", None, 7, "migration"),
        (key, "testapp.limit", 7, 8, "migration"),
    ]
    with pytest.raises(KitConfigError, match="전역 전용"):
        ops.migrate_values(
            state.apps, {"testapp.mode": "a"}, tenant_slug="hanbit", reason="", declared=declared
        )
    assert len(_history()) == 2 and OpsSettings.objects.get(scope_key=key).version == 2


# --- 마이그레이션 되돌림·준비 상태·W131·W132 ---


@pytest.mark.django_db(transaction=True)
def test_migration_rollback_then_forward() -> None:
    plan = rollback(MigrationExecutor(connection), [("kit_core", "0002_outbox")])
    try:
        assert "kit_core_opssettings" not in connection.introspection.table_names()
        assert Client().get("/readyz").json()["checks"]["ops"] == "not_migrated"
        # migrate 의 사전 점검이 새 DB 를 막지 않는다 — 남은 마이그레이션은 경고다
        assert [e.id for e in check_ops_settings_migrated(databases=["default"])] == [
            "kit_core.W131"
        ]
        with pytest.raises(ops.OpsNotMigrated):
            ops.update_ops_settings(
                ops.system_principal("cli:t", "cli"),
                {"testapp.maintenance": True},
                tenant=None,
                reason="",
                entry=ops.trusted_entry("cli"),
            )
    finally:
        # `migrate` 의 사전 점검(`databases` 와 함께 도는 W131·W132)이 막지 않아야 한다
        # kit_core 에 기대는 앱(kit_notify 0005~)도 함께 되돌렸으니 전부 원래 끝점으로 되돌린다
        restore(plan)
    assert OpsSettings.objects.filter(scope_key="*").count() == 1
    assert check_ops_settings_migrated(databases=["default"]) == []
    OpsSettings.objects.filter(scope_key="*").delete()  # 다 적용했는데 전역 행이 없다
    assert [e.id for e in check_ops_settings_migrated(databases=["default"])] == ["kit_core.W132"]
    call_command("kit_ops", "restore-global", stdout=StringIO())
    assert Client().get("/readyz").json()["checks"]["ops"] == "ok"


@pytest.mark.django_db
def test_lost_global_row_does_not_block_migrate_and_kit_ops_restores_it() -> None:
    """적용 뒤 전역 행이 사라져도 `migrate` 사전 점검이 막지 않고(경고 W132), 복구 길은
    `kit_ops restore-global` 이다 — migrate 를 다시 돌려도 0003 은 이미 적용돼 행이 안 생긴다."""
    OpsSettings.objects.filter(scope_key="*").delete()
    (warning,) = check_ops_settings_migrated(databases=["default"])
    assert (warning.id, warning.is_serious()) == ("kit_core.W132", False)
    assert warning.hint is not None and "kit_ops restore-global" in warning.hint
    call_command("migrate", verbosity=0, skip_checks=False)  # 막히지 않는다
    assert Client().get("/readyz").status_code == 503
    with pytest.raises(CommandError, match=r"ops_not_migrated: .*kit_ops restore-global"):
        call_command("kit_ops", "set", "testapp.maintenance=true", "--global", "--reason", "r")
    out = StringIO()
    call_command("kit_ops", "restore-global", stdout=out)
    assert out.getvalue().strip() == "* 전역 행을 다시 만들었다"
    row = OpsSettings.objects.get(scope_key="*")
    assert (row.tenant_id, row.values, row.version) == (None, {}, 0)
    assert check_ops_settings_migrated(databases=["default"]) == []
    out = StringIO()
    call_command("kit_ops", "restore-global", stdout=out)  # 있으면 그대로
    assert out.getvalue().strip() == "* 전역 행이 이미 있다"
    call_command(
        "kit_ops", "set", "testapp.maintenance=true", "--global", "--reason", "r", stdout=StringIO()
    )
    assert OpsSettings.objects.get(scope_key="*").values == {"testapp.maintenance": True}
