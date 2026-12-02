"""외부 식별자(iss·sub·client_id·provider_sub)는 대소문자·끝 공백까지 그대로 비교한다(#138).

MySQL 기본 collation(`utf8mb4_0900_ai_ci`)은 `alice` 와 `ALICE` 를 같다고 본다 — 외부 발급자의
`sub=ALICE` 토큰이 `sub=alice` 로 묶인 다른 사용자로 풀렸다. 이 열들은 MySQL 에서만 이진 collation
을 받는다(PostgreSQL·SQLite 는 원래 구분하므로 DDL 이 그대로다).
"""

from __future__ import annotations

import copy
from collections.abc import Iterator
from datetime import UTC, datetime
from typing import cast

import pytest
from django.conf import settings
from django.contrib.auth.models import User
from django.db import IntegrityError, connection, transaction
from django.db.backends.base.base import BaseDatabaseWrapper
from django.test import override_settings

from sandcorp_kit.auth.jwks import clear_jwks_caches
from sandcorp_kit.auth.models import (
    ExternalIdentity,
    FederatedClient,
    FederatedSubject,
    OAuthClient,
)
from sandcorp_kit.auth.outbound import use_network
from sandcorp_kit.auth.resource import federated_client, federated_user
from sandcorp_kit.auth.testing import FakeIssuer
from sandcorp_kit.auth.tokens import validate_access_token
from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.dbfields import mysql_exact_collation
from sandcorp_kit.core.errors import KitError
from tests.federated_hook import hook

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
    with connection.cursor() as cursor:
        for model, name in EXACT_COLUMNS:
            cursor.execute(
                "SELECT collation_name FROM information_schema.columns "
                "WHERE table_schema = DATABASE() AND table_name = %s AND column_name = %s",
                [model._meta.db_table, name],
            )
            row = cursor.fetchone()
            assert row is not None
            assert row[0] in {"utf8mb4_0900_bin", "utf8mb4_bin"}, (model.__name__, name, row[0])


@pytest.mark.parametrize(
    ("mariadb", "version", "expected"),
    [
        (False, (8, 4, 0), "utf8mb4_0900_bin"),
        (False, (8, 0, 17), "utf8mb4_0900_bin"),
        (False, (8, 0, 16), "utf8mb4_bin"),
        (True, (11, 4, 0), "utf8mb4_bin"),
    ],
)
def test_mysql_collation_by_server(
    mariadb: bool, version: tuple[int, int, int], expected: str
) -> None:
    class Conn:
        mysql_is_mariadb = mariadb
        mysql_version = version

    assert mysql_exact_collation(cast(BaseDatabaseWrapper, Conn())) == expected
