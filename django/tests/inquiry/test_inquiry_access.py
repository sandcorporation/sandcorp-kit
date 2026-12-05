"""문의 열람 기록(접속기록) — 입구마다 한 줄씩(규약: spec/modules/inquiry.md 「열람 기록」).

HTTP 목록·상세(`view`), HTTP 처리(`update`), 앱 MCP 도구(읽기 `view`·처리 `update`), 원문 열기
(`reveal`), 그리고 admin(`test_inquiry_admin.py`)이 같은 규칙 — 마스킹·스코프·기록·원문 없음.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from io import StringIO
from typing import TYPE_CHECKING, Any

import pytest
from django.core.management import call_command
from django.test import Client

from sandcorp_kit.audit.models import AuditEvent
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.errors import InvalidArgs, NeedsHuman, NotPermitted
from sandcorp_kit.core.fields import install_pii_policy, pii_policy
from sandcorp_kit.inquiry import lists, service
from sandcorp_kit.inquiry.lists import INQUIRIES
from sandcorp_kit.inquiry.models import SCOPE_HANDLE, SCOPE_READ, Inquiry
from sandcorp_kit.inquiry.service import Submission
from sandcorp_kit.mcp.registry import TOOLS
from sandcorp_kit.mcp.toolset import ModelAction, ModelToolset
from sandcorp_kit.privacy import access
from sandcorp_kit.privacy.models import AccessLog
from sandcorp_kit.privacy.reveal import reveal
from tests.inquiry_helpers import (
    BODY,
    DASOM,
    EMAIL,
    HANBIT,
    NAME,
    PHONE,
    PLAIN,
    Sites,
    lost_k1,
    principal,
    received,
    store,
)
from tests.mcp_helpers import app_mcp, rpc, send_as

if TYPE_CHECKING:
    from django.test.client import _MonkeyPatchedWSGIResponse as Response

pytestmark = pytest.mark.django_db

IP = "198.51.100.7"
LIST = "/kit/inquiry/"
CONTACT = (SCOPE_READ, "inquiry.read_contact")
MASKED = {
    "name": "홍*동",
    "email": "ho***@example.com",
    "phone": "010-****-5678",
    "contact": "",
    "body": "***",
}
FIELDS = ["name", "email", "phone", "contact", "body"]


def made(sites: Sites) -> Inquiry:
    with with_tenant(sites.hanbit):
        return received(Submission(name=NAME, email=EMAIL, phone=PHONE, body=BODY), ip=IP)


def logs(sites: Sites, action: str) -> list[AccessLog]:
    with with_tenant(sites.hanbit):
        return list(AccessLog.objects.filter(action=action).order_by("chain_seq"))


def no_plain(*things: object) -> None:
    dumped = json.dumps(things, ensure_ascii=False, default=str)
    assert [p for p in (*PLAIN, "enc1:") if p in dumped] == []


# --- HTTP 목록·상세 ---


def test_http_list_logs_one_view_line_with_the_count(sites: Sites) -> None:
    made(sites)
    made(sites)
    got = sites.staff(*CONTACT).get(LIST, headers=HANBIT)
    assert got.status_code == 200
    (line,) = logs(sites, "view")
    assert (line.target_type, line.target_id, line.count) == (Inquiry._meta.label, "", 2)
    assert line.detail == {"fields": FIELDS}
    no_plain(line.detail, line.target_id)


def test_http_detail_logs_one_view_line_with_the_target_and_shows_only_masked(
    sites: Sites,
) -> None:
    created = made(sites)
    made(sites)
    got = sites.staff(*CONTACT).get(f"{LIST}{created.pk}/", headers=HANBIT)
    assert got.status_code == 200
    body = got.json()
    assert {k: body[k] for k in FIELDS} == MASKED
    assert (body["id"], body["status"], body["reply_status"]) == (created.pk, "open", "none")
    no_plain(body)
    (line,) = logs(sites, "view")
    assert (line.target_id, line.count, line.detail) == (created.pk, 1, {"fields": FIELDS})


def test_http_detail_without_the_contact_scope_has_no_contact_columns(sites: Sites) -> None:
    created = made(sites)
    body = sites.staff(SCOPE_READ).get(f"{LIST}{created.pk}/", headers=HANBIT).json()
    assert "name" not in body and "email" not in body and "phone" not in body
    assert body["body"] == "***"
    (line,) = logs(sites, "view")
    assert line.detail == {"fields": ["body"]}


@pytest.mark.parametrize("path", ["", "{pk}/"], ids=["list", "detail"])
def test_http_read_needs_login_and_the_read_scope_and_leaves_no_view_line(
    sites: Sites, path: str
) -> None:
    created = made(sites)
    url = LIST + path.format(pk=created.pk)
    assert Client().get(url, headers=HANBIT).status_code == 401
    assert sites.staff(SCOPE_HANDLE, name="h").get(url, headers=HANBIT).status_code == 403
    assert sites.staff("perm.manage", name="p").get(url, headers=HANBIT).status_code == 403
    assert logs(sites, "view") == []


def test_http_detail_of_unknown_other_tenant_or_with_a_query_leaves_no_view_line(
    sites: Sites,
) -> None:
    created = made(sites)
    reader = sites.staff(*CONTACT)
    assert reader.get(f"{LIST}nope/", headers=HANBIT).status_code == 404
    assert reader.get(f"{LIST}{created.pk}/", headers=DASOM).status_code in (403, 404)
    asked = reader.get(f"{LIST}{created.pk}/?q=x", headers=HANBIT)
    assert (asked.status_code, asked.json()["fields"]) == (400, {"q": ["invalid_filter"]})
    assert logs(sites, "view") == []


class OldSignaturePolicy:
    """`target_id` 가 생기기 전의 커스텀 정책 — `on_read` 가 키워드를 받지 않는다."""

    def __init__(self, inner: Any) -> None:
        self.inner = inner
        self.reads: list[tuple[object, ...]] = []

    def on_read(self, principal: Any, model: Any, fields: Any, count: int) -> None:
        self.reads.append((model, count))

    def __getattr__(self, name: str) -> Any:
        return getattr(self.inner, name)


class NewSignaturePolicy(OldSignaturePolicy):
    def on_read(
        self, principal: Any, model: Any, fields: Any, count: int, *, target_id: object = ""
    ) -> None:
        self.reads.append((model, count, target_id))


class PositionalOnlyPolicy(OldSignaturePolicy):
    """`target_id` 가 위치 전용 선택 인수 — 키워드로는 못 받는다."""

    def on_read(
        self, principal: Any, model: Any, fields: Any, count: int, target_id: object = "", /
    ) -> None:
        self.reads.append((model, count))


def test_a_custom_policy_with_the_old_on_read_signature_still_lists_and_shows_one(
    sites: Sites,
) -> None:
    created = made(sites)
    who = principal(sites.hanbit, *CONTACT, sub="reader")
    previous = pii_policy()
    try:
        old = OldSignaturePolicy(previous)
        install_pii_policy(old)  # type: ignore[arg-type]
        with with_tenant(sites.hanbit):
            assert lists.run(who, {})["items"]  # type: ignore[typeddict-item]
            assert lists.detail(who, created.pk)["id"] == created.pk
        assert [r[1] for r in old.reads] == [1, 1]
        new = NewSignaturePolicy(previous)
        install_pii_policy(new)
        with with_tenant(sites.hanbit):
            lists.run(who, {})
            lists.detail(who, created.pk)
        assert [r[2:] for r in new.reads] == [("",), (created.pk,)]  # 상세만 target_id 를 받는다
        positional = PositionalOnlyPolicy(previous)
        install_pii_policy(positional)  # type: ignore[arg-type]
        with with_tenant(sites.hanbit):
            lists.run(who, {})
            assert lists.detail(who, created.pk)["id"] == created.pk
        assert len(positional.reads) == 2
    finally:
        install_pii_policy(previous)


def test_http_list_refuses_filtering_by_the_submitter(sites: Sites) -> None:
    made(sites)
    reader = sites.staff(*CONTACT)
    asked = reader.get(f"{LIST}?filter[submitter_sub]=u1", headers=HANBIT)
    assert (asked.status_code, asked.json()["error"]) == (400, "invalid_filter")
    assert logs(sites, "view") == []


def test_http_handling_logs_an_update_line_and_is_refused_without_the_scope(
    sites: Sites,
) -> None:
    created = made(sites)
    reader = sites.staff(SCOPE_READ, name="r")
    assert reader.post(f"{LIST}{created.pk}/answer", headers=HANBIT).status_code == 403
    assert logs(sites, "update") == []  # 읽기 스코프만으로는 처리할 수 없다
    kim = sites.staff(SCOPE_HANDLE, name="kim")
    assert kim.post(f"{LIST}{created.pk}/answer", headers=HANBIT).status_code == 200
    (line,) = logs(sites, "update")
    assert (line.target_id, line.detail) == (created.pk, {"edge": "answer"})
    no_plain(line.detail)


# --- 원문 열기(reveal) ---


def test_reveal_logs_the_fields_and_never_the_values(sites: Sites) -> None:
    created = made(sites)
    who = principal(sites.hanbit, "inquiry.read_contact", "privacy.reveal", sub="boss")
    with with_tenant(sites.hanbit):
        got = reveal(who, created, ["name", "body"], reason="고객 확인 전화")
    assert got == {"name": NAME, "body": BODY}
    (line,) = logs(sites, "reveal")
    assert (line.target_id, line.user_id, line.detail) == (
        created.pk,
        "boss",
        {"fields": ["name", "body"]},
    )
    no_plain(line.detail, line.reason)


def test_reveal_of_a_sealed_column_needs_a_reason_whatever_the_global_setting(
    sites: Sites,
) -> None:
    created = made(sites)
    who = principal(sites.hanbit, "inquiry.read_contact", "privacy.reveal", sub="boss")
    with with_tenant(sites.hanbit):
        for field in ("name", "email", "phone", "contact", "body"):
            for reason in ("", "  "):
                with pytest.raises(InvalidArgs):
                    reveal(who, created, [field], reason=reason)
        assert logs(sites, "reveal") == []  # 거부는 접속기록을 남기지 않는다
        reveal(who, created, ["body"], reason="고객 확인 전화")
    (line,) = logs(sites, "reveal")
    assert line.reason == "고객 확인 전화"


def test_reveal_is_refused_without_the_scope_or_when_the_value_is_unreadable(
    sites: Sites,
) -> None:
    created = made(sites)
    with with_tenant(sites.hanbit), pytest.raises(NotPermitted):
        reveal(principal(sites.hanbit, "inquiry.read_contact"), created, ["body"], reason="x")
    pk = store(sites.hanbit)
    boss = principal(sites.hanbit, "inquiry.read_contact", "privacy.reveal")
    with lost_k1(), with_tenant(sites.hanbit):
        row = Inquiry.objects.get(pk=pk)
        with pytest.raises(NeedsHuman):
            reveal(boss, row, ["body"], reason="확인")
    assert logs(sites, "reveal") == []  # 거부·열 수 없음은 열람 기록을 남기지 않는다


# --- 앱 MCP 도구(ModelToolset) ---


def toolset() -> ModelToolset:
    """앱 어댑터가 하는 일 — 읽기는 `INQUIRIES`, 처리는 서비스 함수(`answer`·`close`)."""

    def run_answer(who: Any, pk: object, args: object) -> Inquiry:
        return service.answer(who, str(pk))

    def run_close(who: Any, pk: object, args: object) -> Inquiry:
        return service.close(who, str(pk))

    return ModelToolset(
        Inquiry,
        INQUIRIES,
        scopes={"read": SCOPE_READ},
        singular="inquiry",
        plural="inquiries",
        actions=[
            ModelAction("answer", SCOPE_HANDLE, run_answer),
            ModelAction("close", SCOPE_HANDLE, run_close),
        ],
    )


@pytest.fixture
def mcp_tools() -> Iterator[None]:
    with app_mcp(), TOOLS.override({t.name: t for t in toolset().tools()}):
        yield


def call(entry: str, name: str, scopes: str, **arguments: object) -> Response:
    body = rpc("tools/call", {"name": name, "arguments": arguments})
    return send_as(entry, body, scopes, user="mina")


def structured(response: Response) -> dict[str, Any]:
    found: dict[str, Any] = response.json()["result"]["structuredContent"]
    return found


def test_mcp_list_and_get_mask_and_log_view_lines(
    sites: Sites, mcp_tools: None, mcp_entry: str
) -> None:
    created = made(sites)
    scopes = " ".join(CONTACT)
    listed = structured(call(mcp_entry, "list_inquiries", scopes))
    (item,) = listed["items"]
    assert {k: item[k] for k in FIELDS} == MASKED
    got = structured(call(mcp_entry, "get_inquiry", scopes, id=created.pk))
    assert {k: got[k] for k in FIELDS} == MASKED
    no_plain(listed, got)
    by_target = [(line.target_id, line.count) for line in logs(sites, "view")]
    assert by_target == [("", 1), (created.pk, 1)]
    assert all(line.user_id == "mina" for line in logs(sites, "view"))


def test_mcp_without_the_contact_scope_hides_the_contact_columns(
    sites: Sites, mcp_tools: None, mcp_entry: str
) -> None:
    created = made(sites)
    got = structured(call(mcp_entry, "get_inquiry", SCOPE_READ, id=created.pk))
    assert "name" not in got and "email" not in got and "phone" not in got
    assert got["body"] == "***"
    (line,) = logs(sites, "view")
    assert line.detail == {"fields": ["body"]}


def test_mcp_read_without_the_read_scope_is_denied_with_no_view_line(
    sites: Sites, mcp_tools: None, mcp_entry: str
) -> None:
    created = made(sites)
    for name, arguments in (("list_inquiries", {}), ("get_inquiry", {"id": created.pk})):
        denied = call(mcp_entry, name, SCOPE_HANDLE, **arguments)
        assert denied.json()["error"]["data"]["error"] == "insufficient_scope"
    assert logs(sites, "view") == []


def test_mcp_handling_logs_update_lines_and_needs_the_handle_scope(
    sites: Sites, mcp_tools: None, mcp_entry: str
) -> None:
    created = made(sites)
    denied = call(mcp_entry, "answer_inquiry", SCOPE_READ, id=created.pk)
    assert denied.json()["error"]["data"]["error"] == "insufficient_scope"
    assert logs(sites, "update") == []
    scopes = f"{SCOPE_READ} {SCOPE_HANDLE}"
    done = structured(call(mcp_entry, "answer_inquiry", scopes, id=created.pk))
    assert done["status"] == "answered"
    shut = structured(call(mcp_entry, "close_inquiry", scopes, id=created.pk))
    assert shut["status"] == "closed"
    assert [(line.target_id, line.detail) for line in logs(sites, "update")] == [
        (created.pk, {"edge": "answer"}),
        (created.pk, {"edge": "close"}),
    ]
    no_plain(done, shut, [line.detail for line in logs(sites, "update")])


# --- 사슬·감사 ---


def test_every_entrance_keeps_the_chain_intact_and_audit_free_of_personal_data(
    sites: Sites, mcp_tools: None
) -> None:
    created = made(sites)
    kim = sites.staff(*CONTACT, SCOPE_HANDLE)
    assert kim.get(LIST, headers=HANBIT).status_code == 200
    assert kim.get(f"{LIST}{created.pk}/", headers=HANBIT).status_code == 200
    assert kim.post(f"{LIST}{created.pk}/answer", headers=HANBIT).status_code == 200
    scopes = " ".join(CONTACT)
    assert call("sync", "list_inquiries", scopes).status_code == 200
    with with_tenant(sites.hanbit):
        reveal(
            principal(sites.hanbit, "inquiry.read_contact", "privacy.reveal"),
            created,
            ["body"],
            reason="확인",
        )
        count, broken = access.verify()
        rows = list(AccessLog.objects.values())
        audit = list(AuditEvent.objects.values_list("meta", "changes"))
    assert (count, broken) == (5, None)
    no_plain(rows, audit)
    out = StringIO()
    call_command("kit_privacy", "verify", stdout=out)
    assert "ok hanbit 5" in out.getvalue()
