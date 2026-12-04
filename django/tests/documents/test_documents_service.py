"""문서 서비스 — 발행·연번·멱등·다시 그리기·무효·파일 칸·테넌트 격리.

렌더러 자식은 가짜(`documents_echo_child.py`)다 — 실제 PDF 는 `test_documents_render.py` 가 본다.
design.md M10 「시험 기준」: 연번 동시 발행 중복 0(`test_documents_race.py`) / 렌더링 실패 시 번호를
가진 draft 로 남아 이어 그린다 / 데이터 값이 오류·기록에 나가지 않는다.
"""

from __future__ import annotations

import hashlib
import logging
from collections.abc import Iterator
from contextlib import ExitStack
from datetime import UTC, datetime
from typing import Any

import pytest

from sandcorp_kit.core import events as events_module
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.errors import InsufficientScope, InvalidArgs, NotFound
from sandcorp_kit.documents import render, service
from sandcorp_kit.documents.errors import DocumentConflict, RenderFailed, UnknownTemplate
from sandcorp_kit.documents.models import Document
from sandcorp_kit.storage import service as storage
from tests.documents_helpers import (
    FAILING_COMMAND,
    QUOTE,
    SETTLEMENT,
    Books,
    open_books,
)

pytestmark = pytest.mark.django_db

SEEN: list[tuple[str, dict[str, object]]] = []


@pytest.fixture
def books(monkeypatch: pytest.MonkeyPatch) -> Iterator[Books]:
    SEEN.clear()
    original = events_module.emit

    def spy(name: str, **kwargs: Any) -> object:  # Any: emit 의 인자를 그대로 넘긴다
        SEEN.append((name, dict(kwargs["payload"])))
        return original(name, **kwargs)

    monkeypatch.setattr("sandcorp_kit.documents.service.emit", spy)
    with ExitStack() as stack:
        yield open_books(stack)


def file_of(doc: Document) -> str:
    assert doc.file_id is not None
    return doc.file_id


def events(name: str) -> list[dict[str, object]]:
    return [payload for found, payload in SEEN if found == name]


def issue(books: Books, key: str = "k1", *, type: str = "quote", **data: object) -> Document:
    body: dict[str, object] = {**QUOTE, **data}
    with with_tenant(books.hanbit):
        return service.issue(books.who(), type, body, key=key)


# --- 발행 ---


def test_issue_numbers_stores_pdf_and_hashes(books: Books) -> None:
    doc = issue(books)
    assert (doc.status, doc.number, doc.type, doc.year, doc.seq) == (
        "issued",
        "Q-2026-0001",
        "quote",
        2026,
        1,
    )
    assert doc.pages == 1 and doc.issued_at is not None and doc.template_version == 1
    with with_tenant(books.hanbit):
        stored = storage.get_file(books.who(), file_of(doc))
        pdf = storage.read_bytes(stored)
    assert stored.content_type == "application/pdf" and stored.name == "Q-2026-0001.pdf"
    assert stored.purpose == "documents" and stored.related == f"document:{doc.pk}"
    assert doc.sha256 == hashlib.sha256(pdf).hexdigest() == stored.sha256
    assert "Q-2026-0001" in pdf.decode() and "한빛 학원" in pdf.decode()
    [event] = events("documents.document.issued")
    assert event == {
        "document": doc.pk,
        "type": "quote",
        "number": "Q-2026-0001",
        "sha256": doc.sha256,
    }


def test_numbers_run_per_tenant_type_and_year(books: Books) -> None:
    first, second = issue(books, "a"), issue(books, "b")
    assert (first.number, second.number) == ("Q-2026-0001", "Q-2026-0002")
    settle = issue(books, "c", type="settlement", **SETTLEMENT)
    assert settle.number == "S-2026-0001"  # 종류마다 따로
    with with_tenant(books.dasom):
        other = service.issue(books.who(tenant=books.dasom), "quote", QUOTE, key="a")
    assert other.number == "Q-2026-0001"  # 테넌트마다 따로, 같은 멱등 키도 따로
    books.clock.at = datetime(2026, 12, 31, 15, 30, tzinfo=UTC)  # 서울 시각으로 2027-01-01
    assert issue(books, "d").number == "Q-2027-0001"


def test_same_key_returns_same_document_without_new_number_or_file(books: Books) -> None:
    first = issue(books, "same")
    again = issue(books, "same")
    assert again.pk == first.pk and again.file_id == first.file_id
    assert len(books.docs()) == 1
    assert len(events("documents.document.issued")) == 1
    assert issue(books, "other").number == "Q-2026-0002"


def test_same_key_with_other_request_conflicts(books: Books) -> None:
    issue(books, "same")
    with pytest.raises(DocumentConflict) as changed:
        issue(books, "same", customer="다솜 학원")
    assert changed.value.extra["reason"] == "key"
    with pytest.raises(DocumentConflict) as other_type:
        issue(books, "same", type="settlement", **SETTLEMENT)
    assert other_type.value.extra["reason"] == "key"
    assert len(books.docs()) == 1


def test_issue_requires_scope_and_a_known_template(books: Books) -> None:
    with with_tenant(books.hanbit):
        with pytest.raises(InsufficientScope):
            service.issue(books.who("documents.read"), "quote", QUOTE, key="k")
        with pytest.raises(UnknownTemplate):
            service.issue(books.who(), "nope", QUOTE, key="k")
        with pytest.raises(InvalidArgs):
            service.issue(books.who(), "quote", QUOTE, key="")
    assert books.docs() == []


@pytest.mark.parametrize(
    ("data", "fields"),
    [
        ("text", {"data": ["invalid"]}),
        ({"issuer": "x", "lines": [1]}, {"customer": ["required"]}),
        ({**QUOTE, "lines": []}, {"lines": ["required"]}),
        ({**QUOTE, "logo": "not-an-id"}, {"logo": ["invalid"]}),
        ({**QUOTE, "n": float("nan")}, {"data": ["invalid"]}),
        ({**QUOTE, "big": "가" * 90000}, {"data": ["too_large"]}),
    ],
)
def test_bad_data_is_rejected_without_numbering_or_echoing_values(
    books: Books, data: object, fields: dict[str, list[str]]
) -> None:
    with with_tenant(books.hanbit), pytest.raises(InvalidArgs) as bad:
        service.issue(books.who(), "quote", data, key="k")
    assert bad.value.fields == fields
    assert "한빛" not in str(bad.value) and "샌드코프" not in str(bad.value)
    assert books.docs() == []  # 번호를 쓰지 않았다


# --- 파일 칸 ---


def test_logo_file_goes_to_the_child_and_others_do_not(books: Books) -> None:
    logo = books.logo()
    doc = issue(books, logo=logo.pk)
    with with_tenant(books.hanbit):
        body = storage.read_bytes(storage.get_file(books.who(), file_of(doc))).decode()
    assert f"kit-file:{logo.pk}" in body and body.endswith(f"FILES:{logo.pk}")


def test_logo_of_another_tenant_or_wrong_kind_is_refused(books: Books) -> None:
    foreign = books.logo(tenant=books.dasom)
    with pytest.raises(NotFound):
        issue(books, "a", logo=foreign.pk)
    with pytest.raises(NotFound):
        issue(books, "b", logo="0" * 26)
    pdf = books.logo(content_type="application/pdf")
    with pytest.raises(InvalidArgs):
        issue(books, "c", logo=pdf.pk)
    assert books.docs() == []


def test_logo_needs_read_scope_of_its_purpose(books: Books) -> None:
    logo = books.logo()
    with with_tenant(books.hanbit), pytest.raises(InsufficientScope):
        service.issue(
            books.who("documents.issue"), "quote", {**QUOTE, "logo": logo.pk}, key="k"
        )  # 파일 purpose 읽기 스코프(documents.read)가 없다


def test_undeclared_file_ids_in_html_are_not_handed_to_the_child(books: Books) -> None:
    logo = books.logo()
    doc = issue(books, note=f"kit-file:{logo.pk}")  # 파일 칸이 아닌 값 — 자식에게 주지 않는다
    with with_tenant(books.hanbit):
        body = storage.read_bytes(storage.get_file(books.who(), file_of(doc))).decode()
    assert body.endswith("FILES:")


# --- 렌더링 실패와 다시 그리기 ---


def fail_once(books: Books, key: str = "k1") -> Document:
    """렌더러가 망가진 사이에 발행 → 번호를 가진 draft."""
    with render.use_command(FAILING_COMMAND), pytest.raises(RenderFailed):
        issue(books, key)
    [doc] = [d for d in books.docs() if d.key == key]
    return doc


def test_render_failure_leaves_numbered_draft_then_same_key_resumes(books: Books) -> None:
    draft = fail_once(books)
    assert (draft.status, draft.number, draft.file_id, draft.sha256) == (
        "draft",
        "Q-2026-0001",
        None,
        "",
    )
    assert (draft.render_attempts, draft.render_error) == (1, "output")
    assert events("documents.document.issued") == []
    done = issue(books)  # 같은 멱등 키 — 새 번호가 아니라 그 번호로 이어서
    assert (done.pk, done.status, done.number) == (draft.pk, "issued", "Q-2026-0001")
    assert done.render_error == ""
    assert len(events("documents.document.issued")) == 1
    assert issue(books, "next").number == "Q-2026-0002"


def test_render_failure_message_has_no_data(books: Books, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    with render.use_command(FAILING_COMMAND), pytest.raises(RenderFailed) as failed:
        issue(books)
    text = " ".join([str(failed.value), repr(failed.value.extra), caplog.text])
    assert failed.value.reason == "output" and failed.value.extra == {"reason": "output"}
    assert "한빛" not in text and "샌드코프" not in text and "겨울 특강" not in text
    assert "documents.render_failed" in caplog.text


def test_retry_render_issues_draft_and_is_idempotent(books: Books) -> None:
    draft = fail_once(books)
    with with_tenant(books.hanbit):
        done = service.retry_render(books.who(), draft.pk)
        again = service.retry_render(books.who(), draft.pk)
    assert done.status == "issued" and again.pk == done.pk and again.file_id == done.file_id
    assert len(events("documents.document.issued")) == 1
    with with_tenant(books.hanbit), pytest.raises(InsufficientScope):
        service.retry_render(books.who("documents.read"), draft.pk)


def test_retry_pending_waits_then_retries_then_gives_up(books: Books) -> None:
    fail_once(books)
    with with_tenant(books.hanbit):
        assert service.retry_pending() == service.RetryReport(
            0, 0, 0, 0
        )  # 방금 만든 것은 건드리지 않는다
    books.clock.advance(service.RETRY_AFTER.total_seconds() + 1)
    with render.use_command(FAILING_COMMAND), with_tenant(books.hanbit):
        for _ in range(service.MAX_AUTO_ATTEMPTS - 1):
            assert service.retry_pending().failed == 1
        assert service.retry_pending() == service.RetryReport(0, 0, 0, 1)  # 상한 — 사람이 본다
        assert service.retry_pending(force=True).failed == 1
    with with_tenant(books.hanbit):
        report = service.retry_pending(force=True)
    assert (report.checked, report.issued) == (1, 1)
    assert [d.status for d in books.docs()] == ["issued"]


def test_retry_pending_skips_other_tenants_and_issued(books: Books) -> None:
    issue(books, "ok")
    fail_once(books, "bad")
    books.clock.advance(service.RETRY_AFTER.total_seconds() + 1)
    with with_tenant(books.dasom):
        assert service.retry_pending().checked == 0
    with with_tenant(books.hanbit):
        assert service.retry_pending().issued == 1


def test_late_second_worker_discards_its_file(
    books: Books, monkeypatch: pytest.MonkeyPatch
) -> None:
    """다른 일꾼이 먼저 발행하면 우리가 올린 PDF 는 버리고 먼저 된 문서를 돌려준다."""
    draft = fail_once(books)
    with with_tenant(books.hanbit):
        real = storage.put_bytes
        winner: list[Document] = []
        racing_now: list[bool] = []

        def racing(*args: Any, **kwargs: Any) -> Any:  # Any: 서명을 그대로 넘긴다
            if racing_now:  # 끼어든 다른 일꾼의 올리기는 그대로
                return real(*args, **kwargs)
            racing_now.append(True)
            stored = real(*args, **kwargs)
            # 우리가 올리는 사이 다른 일꾼이 끝냈다
            winner.append(service.retry_render(books.who(), draft.pk))
            return stored

        monkeypatch.setattr(storage, "put_bytes", racing)
        result = service.retry_render(books.who(), draft.pk)
    assert result.pk == winner[0].pk == draft.pk and result.status == "issued"
    assert len(events("documents.document.issued")) == 1


# --- 무효·읽기 ---


def test_void_keeps_number_and_file(books: Books) -> None:
    doc = issue(books)
    with with_tenant(books.hanbit):
        voided = service.void(books.who(), doc.pk, "금액 오기")
        again = service.void(books.who(), doc.pk, "다시")
    assert (voided.status, voided.void_reason, voided.void_at is not None) == (
        "void",
        "금액 오기",
        True,
    )
    assert again.void_reason == "금액 오기"  # 이미 무효 — 그대로
    [event] = events("documents.document.voided")
    assert event == {"document": doc.pk, "type": "quote", "number": "Q-2026-0001"}
    assert issue(books, "next").number == "Q-2026-0002"  # 번호는 다시 쓰이지 않는다
    with pytest.raises(DocumentConflict) as same_key:
        issue(books, "k1")
    assert same_key.value.extra["reason"] == "void"
    with with_tenant(books.hanbit):
        assert storage.get_file(books.who(), file_of(doc)).status == "ready"
        with pytest.raises(DocumentConflict):
            service.download_url(books.who(), doc.pk)


def test_void_of_a_draft_blocks_the_retry(books: Books) -> None:
    draft = fail_once(books)
    with with_tenant(books.hanbit):
        service.void(books.who(), draft.pk, "취소")
        with pytest.raises(DocumentConflict) as retried:
            service.retry_render(books.who(), draft.pk)
    assert retried.value.extra["reason"] == "state"


def test_void_needs_scope_and_reason(books: Books) -> None:
    doc = issue(books)
    with with_tenant(books.hanbit):
        with pytest.raises(InsufficientScope):
            service.void(books.who("documents.issue", "documents.read"), doc.pk, "x")
        with pytest.raises(InvalidArgs):
            service.void(books.who(), doc.pk, "  ")
    assert books.docs()[0].status == "issued"


def test_read_download_and_listing_are_tenant_scoped(books: Books) -> None:
    doc = issue(books)
    issue(books, "q2", type="settlement", **SETTLEMENT)
    with with_tenant(books.hanbit):
        assert service.get_document(books.who(), doc.pk).pk == doc.pk
        assert service.download_url(books.who(), doc.pk)
        assert [d.type for d in service.list_documents(books.who(), type="settlement")] == [
            "settlement"
        ]
        assert len(service.list_documents(books.who())) == 2
        with pytest.raises(InsufficientScope):
            service.get_document(books.who("documents.issue"), doc.pk)
    with with_tenant(books.dasom):
        who = books.who(tenant=books.dasom)
        for call in (service.get_document, service.download_url, service.retry_render):
            with pytest.raises(NotFound):
                call(who, doc.pk)
        with pytest.raises(NotFound):
            service.void(who, doc.pk, "x")
        assert service.list_documents(who) == []
