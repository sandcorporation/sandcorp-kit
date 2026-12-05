"""외부 식별자(iss·sub·client_id·provider_sub)는 대소문자·끝 공백까지 그대로 비교한다(#138).

MySQL 기본 collation(`utf8mb4_0900_ai_ci`)은 `alice` 와 `ALICE` 를 같다고 본다 — 외부 발급자의
`sub=ALICE` 토큰이 `sub=alice` 로 묶인 다른 사용자로 풀렸다. 이 열들은 MySQL 에서만 이진 collation
을 받는다(PostgreSQL·SQLite 는 원래 구분하므로 DDL 이 그대로다).
"""

from __future__ import annotations

import copy
import importlib
from collections.abc import Iterator
from datetime import UTC, datetime
from typing import cast

import pytest
from django.conf import settings
from django.contrib.auth.models import User
from django.core.exceptions import ImproperlyConfigured
from django.db import IntegrityError, NotSupportedError, connection, transaction
from django.db.backends.base.base import BaseDatabaseWrapper
from django.test import Client, override_settings

from sandcorp_kit.auth import cimd
from sandcorp_kit.auth.cimd import CimdRejected, Fetched
from sandcorp_kit.auth.jwks import clear_jwks_caches
from sandcorp_kit.auth.models import (
    ExternalIdentity,
    FederatedClient,
    FederatedSubject,
    OAuthClient,
)
from sandcorp_kit.auth.outbound import use_network
from sandcorp_kit.auth.resource import federated_client, federated_user
from sandcorp_kit.auth.server import find_client
from sandcorp_kit.auth.testing import FakeIssuer, FakeProviders
from sandcorp_kit.auth.tokens import validate_access_token
from sandcorp_kit.core.checks import mysql_support_errors
from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.dbfields import (
    MARIADB_EXACT,
    MYSQL_EXACT,
    mysql_exact_collation,
    unsupported_mysql,
)
from sandcorp_kit.core.errors import KitError
from tests.federated_hook import hook
from tests.social import fake_providers, social_login

ISS = "https://idp.academy.test"
JWKS = "https://idp.academy.test/.well-known/jwks.json"
AUD = "https://api.academy.test/api"
HOOK = "tests.federated_hook.first_federated"
NOW = datetime(2026, 3, 1, 9, 0, tzinfo=UTC)


@pytest.fixture(autouse=True)
def _reset_hook() -> Iterator[None]:
    hook.users, hook.barrier, hook.before_return, hook.calls = [], None, None, 0
    yield


@pytest.fixture
def idp() -> Iterator[FakeIssuer]:
    kit = copy.deepcopy(settings.SANDCORP_KIT)
    cast(dict[str, object], kit["AUTH"])["ON_FIRST_FEDERATED_LOGIN"] = HOOK
    with use_clock(FixedClock(NOW)):
        issuer = FakeIssuer(ISS, JWKS, audience=AUD, tenant_claim="academy")
        clear_jwks_caches()
        with use_network(issuer.network), override_settings(SANDCORP_KIT=kit):
            validate_access_token(issuer.token("warmup"))
            yield issuer
        clear_jwks_caches()


def _user(name: str) -> User:
    return User.objects.create_user(username=name)


def _map(sub: str, user: User, iss: str = ISS) -> FederatedSubject:
    return FederatedSubject.objects.create(iss=iss, sub=sub, user=user, created_at=NOW)


@pytest.mark.django_db
def test_sub_differing_only_in_case_resolves_to_different_users(idp: FakeIssuer) -> None:
    lower, upper = _user("lower"), _user("upper")
    _map("alice", lower)
    _map("ALICE", upper)  # MySQL 기본 collation 이면 유일 제약 위반
    for sub, expected in (("alice", lower), ("ALICE", upper)):
        access = validate_access_token(idp.token(sub, scope="booking.read", tenant="academy"))
        assert federated_user(access) == expected


@pytest.mark.django_db
def test_unmapped_case_variant_is_not_the_mapped_user(idp: FakeIssuer) -> None:
    """`alice` 만 묶여 있을 때 `ALICE` 는 `alice` 의 사용자로 풀리지 않는다 — 가입 정책에 묻는다."""
    alice = _user("alice")
    _map("alice", alice)
    hook.users = [None]
    access = validate_access_token(idp.token("ALICE", scope="booking.read", tenant="academy"))
    with pytest.raises(KitError):
        federated_user(access)
    assert hook.calls == 1  # 빠른 경로가 alice 행을 집었다면 훅까지 오지 않는다
    assert FederatedSubject.objects.filter(sub="ALICE").count() == 0


@pytest.mark.django_db
def test_first_connection_of_case_variant_is_its_own_row(idp: FakeIssuer) -> None:
    alice, shout = _user("alice"), _user("shout")
    _map("alice", alice)
    hook.users = [shout]
    access = validate_access_token(idp.token("ALICE", scope="booking.read", tenant="academy"))
    assert federated_user(access) == shout
    assert sorted(FederatedSubject.objects.values_list("sub", flat=True)) == ["ALICE", "alice"]


@pytest.mark.django_db
def test_trailing_space_is_not_ignored() -> None:
    """MySQL 의 PAD SPACE collation 은 `a` 와 `a ` 도 같다 — NO PAD 이진 collation 이어야 한다."""
    _map("padded", _user("a"))
    _map("padded ", _user("b"))
    assert FederatedSubject.objects.filter(sub="padded").count() == 1


@pytest.mark.django_db
def test_iss_case_is_kept() -> None:
    _map("s", _user("a"), iss="https://IdP.example.test")
    _map("s", _user("b"), iss="https://idp.example.test")
    assert FederatedSubject.objects.filter(iss="https://idp.example.test").count() == 1


@pytest.mark.django_db
def test_exact_duplicate_is_still_refused() -> None:
    _map("dup", _user("a"))
    with pytest.raises(IntegrityError), transaction.atomic():
        _map("dup", _user("b"))


@pytest.mark.django_db
def test_federated_client_id_case_is_kept(idp: FakeIssuer) -> None:
    for client_id in ("svc-a", "SVC-A"):
        FederatedClient.objects.create(iss=ISS, client_id=client_id, name=client_id)
    token = idp.token("SVC-A", scope="booking.read", tenant="academy", client_id="SVC-A")
    access = validate_access_token(token)
    assert federated_client(access).client_id == "SVC-A"


@pytest.mark.django_db
def test_oauth_client_id_case_is_kept() -> None:
    for client_id in ("https://app.test/Meta", "https://app.test/meta"):
        OAuthClient.objects.create(client_id=client_id, created_at=NOW)
    assert OAuthClient.objects.get(client_id="https://app.test/Meta").client_id.endswith("Meta")


@pytest.mark.django_db
def test_social_provider_sub_case_is_kept() -> None:
    first, second = _user("a"), _user("b")
    for user, sub in ((first, "AbC"), (second, "aBc")):
        ExternalIdentity.objects.create(
            user=user, provider="naver", provider_sub=sub, linked_at=NOW
        )
    assert ExternalIdentity.objects.get(provider="naver", provider_sub="aBc").user == second


@pytest.mark.django_db  # MySQL 의 열 정의는 서버 판을 묻는다(연결이 필요)
def test_only_mysql_gets_a_collation() -> None:
    """PostgreSQL·SQLite 의 열 정의는 그대로 — 이진 collation 은 MySQL 에만."""
    field = FederatedSubject._meta.get_field("sub")
    collation = field.db_parameters(connection).get("collation")
    assert (collation is not None) == (connection.vendor == "mysql")


EXACT_COLUMNS = [
    (ExternalIdentity, "provider_sub"),
    (FederatedClient, "iss"),
    (FederatedClient, "client_id"),
    (FederatedSubject, "iss"),
    (FederatedSubject, "sub"),
    (OAuthClient, "client_id"),
]


@pytest.mark.django_db
def test_mysql_columns_are_binary_after_migrate() -> None:
    """마이그레이션이 끝난 실제 열 — 모델 정의가 아니라 information_schema 로 본다."""
    if connection.vendor != "mysql":
        pytest.skip("MySQL 전용")
    expected = mysql_exact_collation(connection)
    with connection.cursor() as cursor:
        for model, name in EXACT_COLUMNS:
            cursor.execute(
                "SELECT collation_name FROM information_schema.columns "
                "WHERE table_schema = DATABASE() AND table_name = %s AND column_name = %s",
                [model._meta.db_table, name],
            )
            row = cursor.fetchone()
            assert row is not None
            assert row[0] == expected, (model.__name__, name, row[0])


# ── 서버 판 ──────────────────────────────────────────────────────────────


class _Conn:
    """`connection.mysql_version`(정수 튜플)·`mysql_is_mariadb` 만 가진 연결."""

    vendor = "mysql"

    def __init__(self, mariadb: bool, version: tuple[int, int, int]) -> None:
        self.mysql_is_mariadb = mariadb
        self.mysql_version = version


def _conn(mariadb: bool, version: tuple[int, int, int]) -> BaseDatabaseWrapper:
    return cast(BaseDatabaseWrapper, _Conn(mariadb, version))


@pytest.mark.parametrize(
    ("mariadb", "version", "expected"),
    [
        (False, (26, 10, 0), MYSQL_EXACT),  # 새 판 번호 체계('26.10.0-cloud')
        (False, (9, 1, 0), MYSQL_EXACT),
        (False, (8, 4, 13), MYSQL_EXACT),
        (False, (8, 0, 17), MYSQL_EXACT),
        (True, (10, 5, 0), MARIADB_EXACT),
        (True, (10, 11, 8), MARIADB_EXACT),
        (True, (11, 4, 2), MARIADB_EXACT),
    ],
)
def test_mysql_collation_by_server(
    mariadb: bool, version: tuple[int, int, int], expected: str
) -> None:
    conn = _conn(mariadb, version)
    assert mysql_exact_collation(conn) == expected
    assert unsupported_mysql(conn) is None
    assert mysql_support_errors({"default": conn}) == []


@pytest.mark.parametrize("version", [(8, 0, 16), (8, 0, 11), (5, 7, 44)])
def test_old_mysql_is_refused_not_padded(version: tuple[int, int, int]) -> None:
    """8.0.17 미만은 PAD SPACE `utf8mb4_bin` 으로 가지 않는다 — 열 정의 때 멈추고 점검이 알린다."""
    conn = _conn(False, version)
    with pytest.raises(NotSupportedError, match=r"8\.0\.17"):
        mysql_exact_collation(conn)
    (error,) = mysql_support_errors({"default": conn, "other": _conn(False, (8, 4, 0))})
    assert error.id == "kit_core.E161"
    assert error.msg.startswith("default: ")


@pytest.mark.parametrize(
    ("server", "mariadb", "version"),
    [
        ("26.10.0-cloud", False, (26, 10, 0)),  # MySQL Enterprise - Cloud
        ("9.1.0", False, (9, 1, 0)),
        ("8.4.13", False, (8, 4, 13)),
        ("8.0.17", False, (8, 0, 17)),
        ("8.0.16", False, (8, 0, 16)),
        ("8.0.11", False, (8, 0, 11)),
        ("10.11.8-MariaDB", True, (10, 11, 8)),
        ("11.4.2-MariaDB-ubu2404", True, (11, 4, 2)),
    ],
)
def test_real_wrapper_parses_server_strings(
    server: str, mariadb: bool, version: tuple[int, int, int]
) -> None:
    """Django 의 판 파싱을 지난 값으로 — 문자열 비교가 아니라 정수 튜플이고 접미사는 뗀다."""
    try:
        mysql_base = importlib.import_module("django.db.backends.mysql.base")
    except ImproperlyConfigured:  # mysqlclient 를 깔지 않은 칸
        pytest.skip("mysqlclient 없음")
    conn = mysql_base.DatabaseWrapper({"NAME": "x", "OPTIONS": {}})
    conn.__dict__["mysql_server_data"] = {"version": server}
    assert (conn.mysql_is_mariadb, conn.mysql_version) == (mariadb, version)
    refused = not mariadb and version < (8, 0, 17)
    assert (unsupported_mysql(conn) is not None) is refused
    assert (len(mysql_support_errors({"default": conn})) == 1) is refused
    field = FederatedSubject._meta.get_field("sub")
    if refused:
        with pytest.raises(NotSupportedError):
            field.db_parameters(conn)
    else:
        expected = MARIADB_EXACT if mariadb else MYSQL_EXACT
        assert field.db_parameters(conn)["collation"] == expected


def test_other_vendors_are_not_checked() -> None:
    class Other:
        vendor = "postgresql"

    assert mysql_support_errors({"default": Other()}) == []
    assert unsupported_mysql(cast(BaseDatabaseWrapper, Other())) is None


# ── 입구: 클라이언트 조회·CIMD·소셜 ─────────────────────────────────────────


def _cimd_fetcher(url: str) -> Fetched:
    return Fetched({"client_id": url, "redirect_uris": ["https://app.test/cb"]}, 60)


def _refusing_fetcher(url: str) -> Fetched:
    raise CimdRejected("dns")


@pytest.mark.django_db
def test_find_client_does_not_resolve_case_variant_to_registered_client() -> None:
    """등록된 `Meta` 의 소문자 주소는 그 행이 아니다(server.find_client)."""
    OAuthClient.objects.create(client_id="https://app.test/Meta", created_at=NOW)
    OAuthClient.objects.create(client_id="AppX", created_at=NOW)
    with cimd.use_fetcher(_refusing_fetcher):
        assert find_client("https://app.test/meta") is None
        assert find_client("appx") is None
        found = find_client("https://app.test/Meta")
        assert found is not None and found.client_id == "https://app.test/Meta"
        assert find_client("AppX") is not None


@pytest.mark.django_db
def test_cimd_case_variant_url_is_its_own_client() -> None:
    """캐시가 살아 있는 `Meta` 문서 행이 `meta` 주소의 클라이언트가 아니다(client_from_metadata)."""
    with use_clock(FixedClock(NOW)), cimd.use_fetcher(_cimd_fetcher):
        upper = cimd.client_from_metadata("https://app.test/Meta")
        lower = cimd.client_from_metadata("https://app.test/meta")
        assert upper is not None and lower is not None
        assert upper.pk != lower.pk
        assert (upper.client_id, lower.client_id) == (
            "https://app.test/Meta",
            "https://app.test/meta",
        )
        assert OAuthClient.objects.count() == 2


@pytest.fixture
def providers() -> Iterator[FakeProviders]:
    with use_clock(FixedClock(NOW)), fake_providers() as fakes:
        yield fakes


@pytest.mark.django_db
def test_social_link_case_variant_sub_is_another_identity(providers: FakeProviders) -> None:
    """`AbC` 가 `lee` 에 묶여 있어도 `abc` 연결은 `identity_in_use` 가 아니다(social.link)."""
    lee, kim = _user("lee"), _user("kim")
    kim.set_password("pw-kim-12345")
    kim.save()
    ExternalIdentity.objects.create(user=lee, provider="naver", provider_sub="AbC", linked_at=NOW)
    client = Client()
    client.post(
        "/kit/auth/login/", {"username": "kim", "password": "pw-kim-12345"}, "application/json"
    )
    response = social_login(client, providers, "naver", "abc", intent="link")
    assert (response.status_code, response.json()) == (
        200,
        {"status": "linked", "provider": "naver"},
    )
    assert ExternalIdentity.objects.get(provider="naver", provider_sub="AbC").user == lee
    assert ExternalIdentity.objects.get(provider="naver", provider_sub="abc").user == kim


@pytest.mark.django_db
def test_social_sign_in_case_variant_sub_is_not_the_linked_user(providers: FakeProviders) -> None:
    """`AbC` 로 묶인 사용자는 `abc` 로 로그인하지 못한다(social.sign_in)."""
    lee = _user("lee")
    ExternalIdentity.objects.create(user=lee, provider="naver", provider_sub="AbC", linked_at=NOW)
    response = social_login(Client(), providers, "naver", "abc")
    assert (response.status_code, response.json()["error"]) == (401, "identity_not_linked")
    assert social_login(Client(), providers, "naver", "AbC").json()["status"] == "ok"
