"""문의 입구 — 공개 접수 HTTP·관리 목록 HTTP. 규칙은 서비스(`test_inquiry_submit.py`)에 있고
여기서는 입구마다 같은 규칙(봉인·권한·테넌트·입력 검사)이 지나는지 본다."""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import TYPE_CHECKING

import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import Client

from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.inquiry.models import Inquiry
from sandcorp_kit.privacy.models import AccessLog
from tests.inquiry_helpers import (
    DASOM,
    HANBIT,
    INPUT,
    PLAIN,
    Sites,
    raw_rows,
    raw_text,
)
from tests.migration_helpers import restore, rollback
from tests.people import login, member

if TYPE_CHECKING:
    from django.test.client import _MonkeyPatchedWSGIResponse as Response

pytestmark = pytest.mark.django_db

SUBMIT = "/kit/inquiry/submit/"
LIST = "/kit/inquiry/"
CONTACT = ("inquiry.read", "inquiry.read_contact")


def post(
    client: Client,
    data: object,
    headers: Mapping[str, str] = HANBIT,
    token: str = "",
) -> Response:
    sent = {**headers, **({"X-CSRFToken": token} if token else {})}
    return client.post(SUBMIT, data=data, content_type="application/json", headers=sent)


# --- 공개 접수 ---


def test_anonymous_submission_is_sealed_and_listed_masked(sites: Sites) -> None:
    answer = post(Client(), INPUT)
    assert (answer.status_code, answer.json()) == (
        201,
        {"status": "received"},
    )  # 번호를 주지 않는다

    (row,) = raw_rows()
    assert len([v for v in row if isinstance(v, str) and v.startswith("enc1:")]) == 4
    assert not [p for p in PLAIN if p in raw_text()]  # 어느 열에도 원문이 없다

    shown = sites.staff(*CONTACT).get(LIST, headers=HANBIT)
    assert shown.status_code == 200
    (item,) = shown.json()["items"]
    assert (item["name"], item["email"], item["phone"], item["body"]) == (
        "홍*동",
        "ho***@example.com",
        "010-****-5678",
        "***",
    )
    assert (item["kind"], item["status"], item["submitter_sub"]) == ("general", "open", "")
    text = json.dumps(shown.json(), ensure_ascii=False)
    assert not [p for p in (*PLAIN, "enc1:") if p in text]
    with with_tenant(sites.hanbit):
        log = AccessLog.objects.get(action="view")  # 목록 조회는 접속기록 한 줄
    assert (log.count, log.detail) == (1, {"fields": ["name", "email", "phone", "contact", "body"]})


def test_submit_rejects_bad_input_with_fields(sites: Sites) -> None:
    answer = post(Client(), {**INPUT, "name": "", "kind": "nope"})
    assert answer.status_code == 400
    assert answer.json()["fields"] == {"name": ["required"], "kind": ["invalid"]}
    assert not raw_rows()


@pytest.mark.parametrize(
    "data",
    [{**INPUT, "extra": "x"}, {**INPUT, "body": 5}, ["list"]],
    ids=["unknown_key", "not_text", "not_object"],
)
def test_submit_rejects_a_wrong_shape(sites: Sites, data: object) -> None:
    assert post(Client(), data).status_code == 400
    assert not raw_rows()


def test_submit_rejects_bad_json_and_other_methods(sites: Sites) -> None:
    client = Client()
    assert (
        client.post(SUBMIT, data="{", content_type="application/json", headers=HANBIT).status_code
        == 400
    )
    assert client.get(SUBMIT, headers=HANBIT).status_code == 405
    assert not raw_rows()


def test_submit_needs_a_tenant_in_multi_mode(sites: Sites) -> None:
    assert post(Client(), INPUT, headers={}).status_code == 400
    assert not raw_rows()


def test_session_submission_must_pass_csrf(sites: Sites) -> None:
    client = Client(enforce_csrf_checks=True)
    client.force_login(member(sites.hanbit, "kim").user)
    refused = post(client, INPUT)
    assert (refused.status_code, refused.json()["error"]) == (403, "csrf_failed")
    assert not raw_rows()  # 익명으로 떨어뜨려 받지 않는다

    client.get("/kit/auth/csrf/", headers=HANBIT)
    token = client.cookies["csrftoken"].value
    accepted = post(client, INPUT, token=token)
    assert accepted.status_code == 201
    with with_tenant(sites.hanbit):
        assert Inquiry.objects.get().submitter_sub  # 회원이면 주체 sub 를 채운다


def test_anonymous_submission_needs_no_csrf_token(sites: Sites) -> None:
    assert post(Client(enforce_csrf_checks=True), INPUT).status_code == 201


# --- 관리 목록 ---


def seeded(sites: Sites) -> None:
    assert post(Client(), INPUT).status_code == 201
    assert post(Client(), {**INPUT, "name": "김영희", "kind": "general"}, DASOM).status_code == 201


def test_list_needs_login_and_the_read_scope(sites: Sites) -> None:
    seeded(sites)
    assert Client().get(LIST, headers=HANBIT).status_code == 401
    assert sites.staff("inquiry.read_contact").get(LIST, headers=HANBIT).status_code == 403
    assert sites.staff("inquiry.handle", name="han").get(LIST, headers=HANBIT).status_code == 403


def test_without_read_contact_the_contact_fields_are_gone(sites: Sites) -> None:
    seeded(sites)
    (item,) = sites.staff("inquiry.read").get(LIST, headers=HANBIT).json()["items"]
    assert not {"name", "email", "phone"} & item.keys()
    assert item["body"] == "***"


@pytest.mark.parametrize("scopes", [("inquiry.read",), CONTACT], ids=["read", "read_contact"])
@pytest.mark.parametrize(
    "query",
    [
        "filter[name]=홍길동",
        "filter[name__in]=홍길동,김영희",
        "filter[email]=hong@example.com",
        "filter[phone]=01012345678",
        "filter[body]=x",
        "filter[contact]=x",
        "filter[contact__in]=x,y",
        "filter[body__gte]=a",
        "name=홍길동",
        "sort=name",
        "sort=-email",
        "sort=phone",
        "sort=body",
        "sort=-contact",
        "q=시간표",
        "q=홍길동",
    ],
)
def test_sealed_columns_cannot_be_searched_filtered_or_sorted(
    sites: Sites,
    scopes: tuple[str, ...],
    query: str,
) -> None:
    seeded(sites)
    answer = sites.staff(*scopes).get(f"{LIST}?{query}", headers=HANBIT)
    assert (answer.status_code, answer.json()["error"]) == (400, "invalid_filter")


def test_list_filters_by_kind_status_and_date_and_sorts(sites: Sites) -> None:
    for kind in ("general", "general"):
        assert post(Client(), {**INPUT, "kind": kind}).status_code == 201
    staff = sites.staff(*CONTACT)
    page = staff.get(
        f"{LIST}?filter[kind]=general&filter[status]=open&sort=-received_at", headers=HANBIT
    ).json()
    assert page["total"] == 2
    assert staff.get(f"{LIST}?filter[status]=closed", headers=HANBIT).json()["total"] == 0
    assert (
        staff.get(f"{LIST}?filter[received_at__gte]=2999-01-01T00:00:00Z", headers=HANBIT).json()[
            "total"
        ]
        == 0
    )


def test_other_tenant_sees_no_rows(sites: Sites) -> None:
    seeded(sites)
    assert sites.staff(*CONTACT).get(LIST, headers=HANBIT).json()["total"] == 1
    other = sites.staff(*CONTACT, tenant=sites.dasom)
    page = other.get(LIST, headers=DASOM).json()
    assert page["total"] == 1 and page["items"][0]["name"] == "김*희"
    assert other.get(LIST, headers=HANBIT).status_code == 403  # 남의 테넌트 문맥으로는 못 읽는다


def test_other_tenant_sees_zero_rows(sites: Sites) -> None:
    assert post(Client(), INPUT).status_code == 201  # 한빛에만 접수
    other = sites.staff(*CONTACT, tenant=sites.dasom).get(LIST, headers=DASOM).json()
    assert (other["total"], other["items"]) == (0, [])


def test_a_non_member_cannot_read_another_tenants_list(sites: Sites) -> None:
    seeded(sites)
    staff = login(member(sites.dasom, "outsider"))
    assert staff.get(LIST, headers=HANBIT).status_code in (401, 403)


# --- 마이그레이션 되돌림 ---


@pytest.mark.django_db(transaction=True)
def test_migration_rolls_back_and_forward() -> None:
    plan = rollback(MigrationExecutor(connection), [("kit_inquiry", "0003_submit_attempt")])
    try:  # 연락처 원문 칸만 되돌린다
        with connection.cursor() as cursor:
            columns = [
                c.name
                for c in connection.introspection.get_table_description(
                    cursor, "kit_inquiry_inquiry"
                )
            ]
        assert "contact" not in columns and "phone" in columns
        plan += rollback(MigrationExecutor(connection), [("kit_inquiry", "0002_sealed_unreadable")])
        # 접수 시도 표도 되돌린다
        names = connection.introspection.table_names()
        assert "kit_inquiry_submitattempt" not in names and "kit_inquiry_inquiry" in names
        # 적용 기록을 다시 읽어 나머지도 되돌린다
        plan += rollback(MigrationExecutor(connection), [("kit_inquiry", None)])
        assert "kit_inquiry_inquiry" not in connection.introspection.table_names()
    finally:
        restore(plan)
    names = connection.introspection.table_names()
    assert "kit_inquiry_inquiry" in names and "kit_inquiry_submitattempt" in names
