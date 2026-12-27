"""`AUDIT["TRUSTED_PROXIES"]`·`AUDIT["IP_STORAGE"]` — 감사 요청 IP(audit.md 「요청 IP」).

IP 를 읽는 규칙(XFF)과 줄이는 규칙(4모드)을 따로 보고, 줄이는 규칙은 기록이 나오는 입구마다 본다:
요청 문맥(`record_change`·`record_security`)·`X-Request-ID` 요청·MCP 엔드포인트·요청 밖
(작업·관리 명령)·`audit_context` 로 직접 넘긴 IP·`inherit`.
"""

import copy
from io import StringIO
from typing import Any

import pytest
from django.conf import settings as django_settings
from django.core.checks import Error
from django.core.management import call_command
from django.http import HttpRequest, HttpResponse
from django.test import Client, RequestFactory, override_settings
from pydantic import BaseModel

from sandcorp_kit.audit import chain
from sandcorp_kit.audit.checks import check_audit_ip
from sandcorp_kit.audit.context import audit_context, current_audit_context
from sandcorp_kit.audit.ip import HASH_LENGTH, client_ip, store
from sandcorp_kit.audit.middleware import AuditMiddleware
from sandcorp_kit.audit.models import AuditEvent
from sandcorp_kit.audit.record import record_change
from sandcorp_kit.audit.security import record_security
from sandcorp_kit.auth.keys import revoke
from sandcorp_kit.auth.models import SigningKey
from sandcorp_kit.auth.testing import install_test_keys
from sandcorp_kit.core.models import Tenant
from sandcorp_kit.core.principal import Principal
from sandcorp_kit.mcp.registry import TOOLS, Tool, ToolContext
from sandcorp_kit.perm.models import Role, RoleAssignment
from tests.mcp_helpers import kit_token, post, rpc
from tests.oauth import oauth_client
from tests.people import member

pytestmark = pytest.mark.django_db

MODES = ["raw", "truncate", "hash", "omit"]
CLIENT = "198.51.100.77"
PROXY = "10.1.2.3"
MCP = "https://api.academy.test/mcp"
JOB = Principal(iss="kit:job", sub="7", kind="user", via="job", display="")


def _audit(**values: object) -> Any:  # Any: override_settings 문맥
    kit: dict[str, Any] = copy.deepcopy(django_settings.SANDCORP_KIT)  # Any: 설정 JSON 모양
    kit["AUDIT"] = {**kit.get("AUDIT", {}), **values}
    return override_settings(SANDCORP_KIT=kit)


def _expect(raw: str, mode: str) -> str:
    """4모드를 같은 규칙으로 직접 적용한 기대값(`CLIENT` 는 IPv4)."""
    if mode == "raw":
        return raw
    if mode == "omit":
        return ""
    with _audit(IP_STORAGE=mode):
        return store(raw)


def _request(remote: str = CLIENT, xff: str | None = None, rid: str = "") -> HttpRequest:
    extra: dict[str, Any] = {"REMOTE_ADDR": remote}  # Any: WSGI environ 값
    if xff is not None:
        extra["HTTP_X_FORWARDED_FOR"] = xff
    if rid:
        extra["HTTP_X_REQUEST_ID"] = rid
    return RequestFactory().get("/x", **extra)


# XFF — 누구의 주소를 믿나 ----------------------------------------------------------


@pytest.mark.parametrize(
    ("proxies", "remote", "xff", "expected"),
    [
        pytest.param([], CLIENT, "203.0.113.5", CLIENT, id="no-list-ignores-xff"),
        pytest.param(["10.0.0.0/8"], CLIENT, "203.0.113.5", CLIENT, id="remote-outside-list"),
        pytest.param(["10.0.0.0/8"], PROXY, None, PROXY, id="no-header"),
        pytest.param(["10.0.0.0/8"], PROXY, "  ", PROXY, id="blank-header"),
        pytest.param(["10.0.0.0/8"], PROXY, CLIENT, CLIENT, id="one-hop"),
        pytest.param(
            ["10.0.0.0/8"], PROXY, f"{CLIENT}, 10.9.9.9, 10.8.8.8", CLIENT, id="trusted-chain"
        ),
        pytest.param(
            ["10.0.0.0/8"], PROXY, f"1.1.1.1, {CLIENT}", CLIENT, id="forged-leftmost-value"
        ),
        pytest.param(
            ["10.0.0.0/8"], PROXY, f"6.6.6.6, 7.7.7.7, {CLIENT}", CLIENT, id="many-forged-left"
        ),
        pytest.param(["10.0.0.0/8"], PROXY, "garbage", PROXY, id="garbage"),
        pytest.param(["10.0.0.0/8"], PROXY, f"{CLIENT}, ", PROXY, id="trailing-empty"),
        pytest.param(["10.0.0.0/8"], PROXY, f"{CLIENT}:443", PROXY, id="port-attached"),
        pytest.param(["10.0.0.0/8"], PROXY, "fe80::1%eth0", PROXY, id="scope-id"),
        pytest.param(["10.0.0.0/8"], PROXY, "10.4.4.4, 10.5.5.5", PROXY, id="all-trusted"),
        pytest.param(
            ["10.0.0.0/8"], PROXY, f"garbage, {CLIENT}", CLIENT, id="garbage-left-of-the-answer"
        ),
        pytest.param(
            ["10.0.0.0/8"], PROXY, f"{CLIENT}, garbage", PROXY, id="garbage-right-of-the-answer"
        ),
        pytest.param(
            ["10.0.0.0/8", "2001:db8::/32"],
            "2001:db8::1",
            "2001:DB9:0:0::7, 2001:db8::5",
            "2001:db9::7",
            id="ipv6-canonical",
        ),
        pytest.param(
            ["2001:db8::/32"], "2001:db8::1", "10.0.0.9", "10.0.0.9", id="v4-client-behind-v6-proxy"
        ),
        pytest.param(["2001:db8::/32"], PROXY, CLIENT, PROXY, id="v4-peer-not-in-v6-list"),
        pytest.param(["10.0.0.0/8"], "::ffff:10.1.2.3", CLIENT, CLIENT, id="v4-mapped-peer"),
        pytest.param(["10.1.2.3"], PROXY, CLIENT, CLIENT, id="single-address-is-a-network"),
        pytest.param(["bad", "10.0.0.0/8"], PROXY, CLIENT, CLIENT, id="bad-entry-skipped"),
        pytest.param(["bad", 5], PROXY, CLIENT, PROXY, id="all-bad-means-empty"),
    ],
)
def test_client_ip_reads_xff_from_the_right(
    proxies: list[object], remote: str, xff: str | None, expected: str
) -> None:
    with _audit(TRUSTED_PROXIES=proxies):
        assert client_ip(_request(remote, xff)) == expected


def test_xff_is_ignored_without_setting() -> None:
    assert client_ip(_request(PROXY, "203.0.113.5")) == PROXY


# 저장 형식 -----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("198.51.100.77", "198.51.100.0"),
        ("2001:db8:1234:5678:9abc:def0:1:2", "2001:db8:1234::"),
        ("::ffff:198.51.100.77", "198.51.100.0"),
        ("::1", "::"),
        ("not-an-address", ""),
        ("fe80::1%eth0", ""),
        ("", ""),
    ],
)
def test_truncate(raw: str, expected: str) -> None:
    with _audit(IP_STORAGE="truncate"):
        assert store(raw) == expected


def test_hash_is_keyed_stable_and_fits_the_column() -> None:
    with _audit(IP_STORAGE="hash"):
        a = store(CLIENT)
        assert a == store(CLIENT)
        column: Any = AuditEvent._meta.get_field("ip")  # Any: 열 종류별 속성
        assert len(a) == HASH_LENGTH <= column.max_length
        assert a not in CLIENT and CLIENT not in a
        assert a != store("198.51.100.78")
        assert store("::ffff:198.51.100.77") == a  # 같은 주소는 표기가 달라도 같은 값
        assert store("") == ""
        with override_settings(SECRET_KEY="another-" + "x" * 50):
            assert store(CLIENT) != a  # 키는 서버 비밀에서 파생한다


def test_raw_and_default_are_unchanged() -> None:
    assert store(CLIENT) == CLIENT
    with _audit(IP_STORAGE="raw"):
        assert store("2001:db8::1") == "2001:db8::1"
    with _audit(IP_STORAGE="omit"):
        assert store(CLIENT) == ""


def test_unknown_mode_at_runtime_stores_nothing() -> None:
    with _audit(IP_STORAGE="oops"):
        assert store(CLIENT) == ""


# 입구마다 같은 규칙 ----------------------------------------------------------------


def _through_middleware(
    request: HttpRequest, *, change: bool = True, security: bool = True
) -> HttpResponse:
    def view(_: HttpRequest) -> HttpResponse:
        if change:
            record_change("x.changed", target_type="thing", target_id=1, changes={})
        if security:
            record_security("x.denied", "rule")
        return HttpResponse()

    return AuditMiddleware(view)(request)


@pytest.mark.parametrize("mode", MODES)
def test_request_context_applies_to_both_write_paths(mode: str) -> None:
    with _audit(IP_STORAGE=mode):
        _through_middleware(_request(rid="req-a"))
    rows = {r.action: r for r in AuditEvent.objects.filter(request_id="req-a")}
    assert set(rows) == {"x.changed", "x.denied"}
    assert rows["x.changed"].kind == "change"
    assert rows["x.denied"].kind == "security"  # 별도 연결 경로
    assert rows["x.changed"].ip == rows["x.denied"].ip == _expect(CLIENT, mode)


@pytest.mark.parametrize("mode", MODES)
def test_proxy_forwarded_address_is_reduced_the_same(mode: str) -> None:
    with _audit(IP_STORAGE=mode, TRUSTED_PROXIES=["10.0.0.0/8"]):
        response = _through_middleware(_request(PROXY, f"1.1.1.1, {CLIENT}", rid="req-b"))
    assert response["X-Request-ID"] == "req-b"
    ips = set(AuditEvent.objects.filter(request_id="req-b").values_list("ip", flat=True))
    assert ips == {_expect(CLIENT, mode)}
    assert PROXY not in ips


@pytest.mark.parametrize("mode", MODES)
def test_forged_xff_from_untrusted_peer_never_reaches_the_row(mode: str) -> None:
    with _audit(IP_STORAGE=mode, TRUSTED_PROXIES=["10.0.0.0/8"]):
        _through_middleware(_request(CLIENT, "203.0.113.200", rid="req-c"))
    ips = set(AuditEvent.objects.filter(request_id="req-c").values_list("ip", flat=True))
    assert ips == {_expect(CLIENT, mode)}


@pytest.mark.parametrize("mode", MODES)
def test_audit_context_reduces_a_raw_ip_and_inherit_keeps_the_reduced_value(mode: str) -> None:
    with _audit(IP_STORAGE=mode):
        with audit_context(JOB, request_id="job-1", ip=CLIENT):
            record_change("x.job", target_type="thing", target_id=1, changes={})
            record_security("x.job.denied", "rule")
        outer = _request(rid="req-d")

        def view(_: HttpRequest) -> HttpResponse:
            ctx = current_audit_context()
            with audit_context(JOB, inherit=ctx):  # 가져오기·MCP 처럼 바깥 문맥을 잇는다
                record_change("x.inherit", target_type="thing", target_id=1, changes={})
            return HttpResponse()

        AuditMiddleware(view)(outer)
    job = AuditEvent.objects.filter(request_id="job-1")
    assert job.count() == 2
    assert {r.ip for r in job} == {_expect(CLIENT, mode)}
    inherited = AuditEvent.objects.get(action="x.inherit")
    assert inherited.request_id == "req-d"
    assert inherited.ip == _expect(CLIENT, mode)  # 해시를 두 번 하지 않는다


@pytest.mark.parametrize("mode", MODES)
def test_outside_a_request_there_is_no_ip_in_any_mode(mode: str) -> None:
    install_test_keys()
    with _audit(IP_STORAGE=mode):
        record_change("x.bare", target_type="thing", target_id=1, changes={})  # 문맥 없음
        record_security("x.bare.denied", "rule")
        with audit_context(JOB, request_id="job-2"):  # 작업
            record_change("x.job2", target_type="thing", target_id=1, changes={})
        out = StringIO()
        call_command("kit_keys", "rotate", "EdDSA", stdout=out)  # 관리 명령
        revoke(SigningKey.objects.filter(status="active").first().kid)  # type: ignore[union-attr]
    assert AuditEvent.objects.filter(action__in=["x.bare", "x.bare.denied", "x.job2"]).count() == 3
    assert AuditEvent.objects.filter(action="auth.key.revoked").exists()
    assert set(AuditEvent.objects.values_list("ip", flat=True)) == {""}


# MCP 엔드포인트 --------------------------------------------------------------------


class _NoArgs(BaseModel):
    pass


def _tool_read(ctx: ToolContext, args: _NoArgs) -> dict[str, object]:
    return {}


READ = Tool(
    name="t_read",
    description="r",
    scope="thing.read",
    args=_NoArgs,
    handler=_tool_read,
    read_only=True,
)
WRITE = Tool(name="t_write", description="w", scope="thing.write", args=_NoArgs, handler=_tool_read)


@pytest.fixture
def token() -> str:
    install_test_keys()
    hanbit = Tenant.objects.create(slug="hanbit", name="한빛")
    role = Role.objects.create(tenant=hanbit, key="all", name="all", scopes=["thing.read"])
    agent = member(hanbit, "agent")
    RoleAssignment.objects.create(membership=agent, role=role)
    app = oauth_client("claude", scopes=("thing.read", "thing.write"))
    return kit_token(agent.user, app, hanbit, scope="thing.read thing.write", resource=MCP)


@pytest.mark.parametrize("mode", MODES)
def test_mcp_endpoint_records_use_the_reduced_ip(token: str, mode: str) -> None:
    tools = {READ.name: READ, WRITE.name: WRITE}
    headers = {"X-Tenant": "hanbit", "X-Request-ID": "mcp-1"}
    http = Client(REMOTE_ADDR=PROXY)
    with _audit(IP_STORAGE=mode, TRUSTED_PROXIES=["10.0.0.0/8"]), TOOLS.override(tools):
        call = rpc("tools/call", {"name": "t_read", "arguments": {}})
        ok = post(http, call, token=token, **headers, **{"X-Forwarded-For": f"9.9.9.9, {CLIENT}"})
        denied_call = rpc("tools/call", {"name": "t_write", "arguments": {}})
        denied = post(http, denied_call, token=token, **headers, **{"X-Forwarded-For": CLIENT})
    assert ok.status_code == 200
    assert denied.status_code == 200  # 토큰에는 thing.write 가 있고 역할이 막는다(#394)
    assert denied.json()["result"]["isError"] is True
    called = AuditEvent.objects.get(action="mcp.tool.called", request_id="mcp-1")
    refused = AuditEvent.objects.get(kind="security", action="thing.write", request_id="mcp-1")
    assert called.via == refused.via == "mcp"
    assert called.ip == refused.ip == _expect(CLIENT, mode)


# 해시 사슬 ------------------------------------------------------------------------


@pytest.mark.parametrize("mode", ["truncate", "hash", "omit"])
def test_chain_verifies_for_reduced_rows(mode: str) -> None:
    assert chain.enabled()
    with _audit(IP_STORAGE=mode, TRUSTED_PROXIES=["10.0.0.0/8"]):
        _through_middleware(_request(PROXY, CLIENT, rid="req-e"))
        with audit_context(JOB, ip=CLIENT):
            record_change("x.job", target_type="thing", target_id=1, changes={})
    assert AuditEvent.objects.exclude(chain="").count() >= 3
    assert all(broken is None for _, _, broken in chain.verify())


# 기동 시 시스템 검사 --------------------------------------------------------------


def test_check_accepts_defaults_and_good_values() -> None:
    assert check_audit_ip() == []
    with _audit(IP_STORAGE="hash", TRUSTED_PROXIES=["10.0.0.0/8", "2001:db8::/32", "192.0.2.1"]):
        assert check_audit_ip() == []
    with _audit(TRUSTED_PROXIES=[]):
        assert check_audit_ip() == []


@pytest.mark.parametrize("bad", ["HASH", "", "none", None, ["hash"], 1])
def test_check_rejects_unknown_storage_at_startup(bad: object) -> None:
    with _audit(IP_STORAGE=bad):
        (error,) = check_audit_ip()
    assert isinstance(error, Error)
    assert error.id == "kit_audit.E001"


@pytest.mark.parametrize(
    "bad", ["10.0.0.0/8", ["10.0.0.0/33"], ["nope"], [""], [10], [["10.0.0.0/8"]], 5, None]
)
def test_check_rejects_bad_proxy_list_at_startup(bad: object) -> None:
    with _audit(TRUSTED_PROXIES=bad):
        (error,) = check_audit_ip()
    assert isinstance(error, Error)
    assert error.id == "kit_audit.E002"


# 설정 형식 오류(`AUDIT` 가 dict 가 아님) — 부재와 다르다 --------------------------------

BAD_SECTIONS: list[object] = [[{"IP_STORAGE": "omit"}], "omit", 5, None, ("IP_STORAGE",)]


def _kit_with(audit: object) -> Any:  # Any: override_settings 문맥
    kit: dict[str, Any] = copy.deepcopy(django_settings.SANDCORP_KIT)  # Any: 설정 JSON 모양
    kit["AUDIT"] = audit
    return override_settings(SANDCORP_KIT=kit)


def test_absent_audit_section_is_the_default_not_an_error() -> None:
    kit: dict[str, Any] = copy.deepcopy(django_settings.SANDCORP_KIT)  # Any: 설정 JSON 모양
    kit.pop("AUDIT", None)
    with override_settings(SANDCORP_KIT=kit):
        assert check_audit_ip() == []
        assert store(CLIENT) == CLIENT


@pytest.mark.parametrize("bad", BAD_SECTIONS)
def test_check_rejects_a_non_mapping_audit_section(bad: object) -> None:
    with _kit_with(bad):
        (error,) = check_audit_ip()
    assert isinstance(error, Error)
    assert error.id == "kit_audit.E003"


@pytest.mark.parametrize("bad", BAD_SECTIONS)
def test_non_mapping_audit_section_at_runtime_stores_nothing(bad: object) -> None:
    """검사를 건너뛴 기동에서도 원문 IP 는 저장되지 않는다(omit 으로 닫힌다)."""
    with _kit_with(bad):
        assert store(CLIENT) == ""
        assert client_ip(_request(PROXY, CLIENT)) == PROXY  # 읽기도 신뢰 프록시 없음으로 닫힌다
        _through_middleware(_request(PROXY, CLIENT, rid="req-bad"))
    ips = set(AuditEvent.objects.filter(request_id="req-bad").values_list("ip", flat=True))
    assert ips == {""}


# 매핑 IPv6 — 망도 주소와 같은 규칙으로 IPv4 로 본다 ---------------------------------------

PEERS = [PROXY, f"::ffff:{PROXY}"]
NETS = ["10.0.0.0/8", "::ffff:10.0.0.0/104", "::ffff:a00:0/104", "10.1.2.3", f"::ffff:{PROXY}"]


@pytest.mark.parametrize("peer", PEERS)
@pytest.mark.parametrize("net", NETS)
def test_peer_and_proxy_list_match_whatever_form_each_is_written_in(peer: str, net: str) -> None:
    with _audit(TRUSTED_PROXIES=[net]):
        assert check_audit_ip() == []
        assert client_ip(_request(peer, CLIENT)) == CLIENT


@pytest.mark.parametrize("peer", PEERS)
@pytest.mark.parametrize("net", ["11.0.0.0/8", "::ffff:11.0.0.0/104"])
def test_a_mapped_net_that_does_not_contain_the_peer_trusts_nothing(peer: str, net: str) -> None:
    with _audit(TRUSTED_PROXIES=[net]):
        assert client_ip(_request(peer, CLIENT)) == peer


def test_mapped_proxy_inside_xff_is_skipped_like_its_v4_form() -> None:
    with _audit(TRUSTED_PROXIES=["::ffff:10.0.0.0/104"]):
        assert client_ip(_request(PROXY, f"{CLIENT}, ::ffff:10.9.9.9")) == CLIENT


@pytest.mark.parametrize("net", ["::ffff:10.0.0.0/64", "::ffff:10.0.0.0/95", "::ffff:0:0/80"])
def test_check_rejects_a_mapped_cidr_it_cannot_normalize(net: str) -> None:
    with _audit(TRUSTED_PROXIES=[net]):
        (error,) = check_audit_ip()
        assert client_ip(_request(PROXY, CLIENT)) == PROXY  # 검사를 건너뛰어도 믿지 않는다
    assert isinstance(error, Error)
    assert error.id == "kit_audit.E002"
    assert "96" in error.msg
