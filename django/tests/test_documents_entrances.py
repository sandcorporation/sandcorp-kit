"""문서 입구 — HTTP·관리 명령·주기 작업·설정 점검·앱 등록.

규칙은 서비스 한 곳(`test_documents_service.py`)에 있고, 여기서는 **모든 입구**가
같은 규칙을 지나는지
본다: 인증·스코프·테넌트 격리·본문 검사·실패 응답에 데이터가 없음.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from contextlib import ExitStack
from datetime import UTC, datetime
from io import StringIO
from typing import TYPE_CHECKING, cast

import pytest
from django.core.management import CommandError, call_command
from django.test import Client

from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.errors import FeatureUnavailable
from sandcorp_kit.documents import checks, render, service
from sandcorp_kit.jobs.registry import JOBS, JobContext
from sandcorp_kit.storage.policy import registered
from tests.documents_helpers import FAILING_COMMAND, QUOTE, Books, open_books
from tests.people import login, member

if TYPE_CHECKING:
    from django.test.client import _MonkeyPatchedWSGIResponse as Response

pytestmark = pytest.mark.django_db

HANBIT = {"X-Tenant": "hanbit"}
DASOM = {"X-Tenant": "dasom"}
BASE = "/kit/documents/documents"


@pytest.fixture
def books() -> Iterator[Books]:
    with ExitStack() as stack:
        yield open_books(stack)


def api(client: Client, path: str, data: object, headers: dict[str, str]) -> Response:
    return client.post(path, data=data, content_type="application/json", headers=headers)


def issue_body(key: str = "k1", **extra: object) -> dict[str, object]:
    return {"type": "quote", "key": key, "data": QUOTE, **extra}


# --- HTTP ---


def test_http_flow_issue_list_detail_download_void(books: Books) -> None:
    staff = login(member(books.hanbit, "kim", "staff"))
    admin = login(member(books.hanbit, "owner", "admin"))
    made = api(staff, BASE, issue_body(ref="order:7"), HANBIT)
    assert made.status_code == 201
    body = made.json()
    assert (body["number"], body["status"], body["ref"], body["pages"]) == (
        "Q-2026-0001",
        "issued",
        "order:7",
        1,
    )
    assert len(body["sha256"]) == 64 and "data" not in body and "file" not in body
    did = body["id"]

    assert (
        api(staff, BASE, issue_body(ref="order:7"), HANBIT).json()["id"] == did
    )  # 같은 키 — 같은 문서
    listed = staff.get(f"{BASE}?type=quote&ref=order:7", headers=HANBIT).json()["documents"]
    assert [d["id"] for d in listed] == [did]
    assert staff.get(f"{BASE}?type=settlement", headers=HANBIT).json() == {"documents": []}
    assert staff.get(f"{BASE}/{did}", headers=HANBIT).json()["number"] == "Q-2026-0001"
    assert staff.get(f"{BASE}/{did}/download", headers=HANBIT).json()["url"]
    for shown in (listed, staff.get(f"{BASE}/{did}", headers=HANBIT).json()):
        assert "한빛" not in json.dumps(shown, ensure_ascii=False)  # 데이터 스냅숏은 싣지 않는다

    assert (
        api(staff, f"{BASE}/{did}/void", {"reason": "오기"}, HANBIT).status_code == 403
    )  # 무효는 원장만
    voided = api(admin, f"{BASE}/{did}/void", {"reason": "오기"}, HANBIT)
    assert (voided.status_code, voided.json()["status"]) == (200, "void")
    assert staff.get(f"{BASE}/{did}/download", headers=HANBIT).status_code == 409


def test_http_requires_login_and_scope(books: Books) -> None:
    doc = books.issue()
    anonymous, viewer = Client(), login(member(books.hanbit, "yu", "viewer"))
    routes = (
        ("post", BASE),
        ("get", BASE),
        ("get", f"{BASE}/{doc.pk}"),
        ("get", f"{BASE}/{doc.pk}/download"),
        ("post", f"{BASE}/{doc.pk}/retry"),
        ("post", f"{BASE}/{doc.pk}/void"),
    )
    for method, path in routes:
        assert getattr(anonymous, method)(path, headers=HANBIT).status_code == 401, path
        assert getattr(viewer, method)(path, headers=HANBIT).status_code == 403, path
    assert api(viewer, BASE, issue_body("v"), HANBIT).status_code == 403
    assert books.docs() == [doc]  # 번호를 쓰지 않았다


def test_http_other_tenant_member_gets_404(books: Books) -> None:
    doc = books.issue()
    outsider = login(member(books.dasom, "park", "admin"))
    for method, path in (
        ("get", f"{BASE}/{doc.pk}"),
        ("get", f"{BASE}/{doc.pk}/download"),
        ("post", f"{BASE}/{doc.pk}/retry"),
    ):
        assert getattr(outsider, method)(path, headers=DASOM).status_code == 404, path
    assert api(outsider, f"{BASE}/{doc.pk}/void", {"reason": "x"}, DASOM).status_code == 404
    assert outsider.get(BASE, headers=DASOM).json() == {"documents": []}
    assert books.docs()[0].status == "issued"


@pytest.mark.parametrize(
    ("body", "code"),
    [
        (b"not json", "invalid_args"),
        (b"[1]", "invalid_args"),
        (json.dumps({"key": "k", "data": QUOTE}).encode(), "invalid_args"),  # type 없음
        (json.dumps({"type": "quote", "data": QUOTE}).encode(), "invalid_args"),  # key 없음
        (json.dumps({"type": "quote", "key": "k", "data": "x"}).encode(), "invalid_args"),
        (json.dumps({"type": "quote", "key": "k", "data": {}}).encode(), "invalid_args"),
        (json.dumps({"type": "quote", "key": 5, "data": QUOTE}).encode(), "invalid_args"),
        (json.dumps({"type": "nope", "key": "k", "data": QUOTE}).encode(), "unknown_template"),
    ],
)
def test_http_bad_bodies_are_400(books: Books, body: bytes, code: str) -> None:
    staff = login(member(books.hanbit, "kim", "staff"))
    got = staff.post(BASE, data=body, content_type="application/json", headers=HANBIT)
    assert (got.status_code, got.json()["error"]) == (400, code)
    assert "한빛" not in got.content.decode() and books.docs() == []


def test_http_methods_are_limited(books: Books) -> None:
    staff = login(member(books.hanbit, "kim", "staff"))
    assert staff.put(BASE, headers=HANBIT).status_code == 405
    assert staff.delete(f"{BASE}/x", headers=HANBIT).status_code == 405
    assert staff.get(f"{BASE}/x/void", headers=HANBIT).status_code == 405


def test_http_render_failure_is_500_without_data_then_retry_issues(books: Books) -> None:
    staff = login(member(books.hanbit, "kim", "staff"))
    with render.use_command(FAILING_COMMAND):
        failed = api(staff, BASE, issue_body(), HANBIT)
    assert (failed.status_code, failed.json()["error"]) == (500, "render_failed")
    assert failed.json()["reason"] == "output" and "한빛" not in failed.content.decode()
    [draft] = books.docs()
    assert (draft.status, draft.number) == ("draft", "Q-2026-0001")
    assert staff.get(f"{BASE}/{draft.pk}/download", headers=HANBIT).status_code == 409
    done = api(staff, f"{BASE}/{draft.pk}/retry", {}, HANBIT)
    assert (done.status_code, done.json()["status"]) == (200, "issued")


# --- 관리 명령 ---


def test_command_retry_is_per_tenant(books: Books) -> None:
    with render.use_command(FAILING_COMMAND), with_tenant(books.hanbit), pytest.raises(Exception):  # noqa: B017 — RenderFailed
        service.issue(books.who(), "quote", QUOTE, key="k")
    books.clock.advance(service.RETRY_AFTER.total_seconds() + 1)
    out = StringIO()
    call_command("kit_documents", "retry", "--tenant", "dasom", stdout=out)
    assert "dasom: 확인 0" in out.getvalue() and books.docs()[0].status == "draft"
    call_command("kit_documents", "retry", stdout=out)
    assert "hanbit: 확인 1 발행 1" in out.getvalue() and books.docs()[0].status == "issued"


def test_command_check_reports_fonts_or_fails(
    books: Books, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        render, "require_renderer", lambda: None
    )  # 실제 적재는 자식 한 번에 CPU 0.5초
    out = StringIO()
    call_command("kit_documents", "check", stdout=out)
    assert "정상: 글꼴 Pretendard" in out.getvalue()
    with render.use_command(FAILING_COMMAND), pytest.raises(CommandError, match="output"):
        call_command("kit_documents", "check")

    def missing() -> None:
        raise FeatureUnavailable("documents", "렌더러 없음")

    monkeypatch.setattr(render, "require_renderer", missing)
    with pytest.raises(CommandError, match="렌더러 없음"):
        call_command("kit_documents", "check")


# --- 주기 작업 ---


def test_periodic_job_retries_drafts_of_its_tenant(books: Books) -> None:
    from sandcorp_kit.documents.jobs import retry_render

    assert JOBS["documents.render.retry"].scope == "tenant"
    with render.use_command(FAILING_COMMAND), with_tenant(books.hanbit), pytest.raises(Exception):  # noqa: B017 — RenderFailed
        service.issue(books.who(), "quote", QUOTE, key="k")
    books.clock.advance(service.RETRY_AFTER.total_seconds() + 1)
    run = JobContext("documents.render.retry", books.hanbit, datetime(2026, 12, 2, tzinfo=UTC), 1)
    with with_tenant(books.dasom):
        assert cast("dict[str, int]", retry_render(run))["checked"] == 0
    with with_tenant(books.hanbit):
        assert retry_render(run) == {"checked": 1, "issued": 1, "failed": 0, "stuck": 0}
    assert [d.status for d in books.docs()] == ["issued"]


# --- 설정 점검·앱 등록 ---


def test_app_registers_templates_and_purpose() -> None:
    from sandcorp_kit.documents.templates import TEMPLATES

    assert {("quote", 1), ("settlement", 1)} <= set(TEMPLATES)
    found = registered("documents")
    assert found is not None and found.content_types == {"application/pdf"}
    assert (found.write_scope, found.read_scope) == ("documents.issue", "documents.read")


def test_check_warns_without_weasyprint_and_errors_without_storage(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert [m.id for m in checks.check_documents()] == []
    monkeypatch.setattr("importlib.util.find_spec", lambda name: None)
    assert [m.id for m in checks.check_documents()] == ["kit_documents.W001", "kit_documents.W005"]
    monkeypatch.setattr(
        "django.apps.apps.is_installed", lambda name: name != "sandcorp_kit.storage"
    )
    assert [m.id for m in checks.check_documents()] == [
        "kit_documents.E001",
        "kit_documents.W001",
        "kit_documents.W005",
    ]
