"""전자서명 서비스 — 문서 판 결속·연락처 코드·동의·서명·완료본·교부·뒷정리.

입구(HTTP·명령·작업)가 같은 규칙을 지나는지는 `test_documents_sign_entrances.py` 가 본다.
"""

from __future__ import annotations

import hashlib
import logging
from collections.abc import Iterator
from contextlib import ExitStack

import pytest

from sandcorp_kit.audit.models import AuditEvent
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.errors import (
    FeatureUnavailable,
    InvalidArgs,
    NotFound,
    NotPermitted,
)
from sandcorp_kit.documents import service, signing
from sandcorp_kit.documents.errors import DocumentConflict
from sandcorp_kit.documents.models import Document, Signature, SignRequest
from sandcorp_kit.notify.models import Message
from sandcorp_kit.storage import service as storage
from sandcorp_kit.storage import slots
from sandcorp_kit.storage.models import StoredFile
from tests.documents_helpers import Books, open_books
from tests.documents_sign_helpers import (
    CONTACT,
    PHONE,
    PNG_B64,
    SIGN,
    Link,
    inbox,
    phone_is_fake,
    request_link,
    worker,
)

pytestmark = pytest.mark.django_db


@pytest.fixture
def books() -> Iterator[Books]:
    with ExitStack() as stack:
        stack.enter_context(phone_is_fake())
        yield open_books(stack)


def sign_it(link: Link, access: str, **over: object) -> signing.Signed:
    args: dict[str, object] = {
        "method": "typed",
        "consent_accepted": True,
        "consent_version": signing.CONSENT_VERSION,
        "typed_name": "김서명",
        "ip": "203.0.113.7",
        "user_agent": "pytest",
    }
    args.update(over)
    with with_tenant(link.books.hanbit):
        return signing.sign(link.token, access, **args)  # type: ignore[arg-type]


def reason(error: pytest.ExceptionInfo[DocumentConflict]) -> str:
    return error.value.extra["reason"]


# --- 요청 ---


def test_request_is_bound_to_the_issued_revision_and_sends_a_link(books: Books) -> None:
    doc = books.issue()
    link = request_link(books, doc)
    req = link.reload()
    assert (req.document_sha256, req.document_revision) == (doc.sha256, doc.revision)
    assert (req.status, req.contact_kind) == ("sent", "email")
    assert link.token.startswith(f"{books.hanbit.pk}.{req.pk}.")
    # 저장은 해시뿐 — 토큰 원문이 어디에도 없다
    assert (
        link.token not in req.token_hash
        and signing.hash_secret("link", link.token) == req.token_hash
    )
    assert "서명 요청" in inbox(CONTACT)[-1].subject


def test_phone_contact_is_canonical_and_masked(books: Books) -> None:
    link = request_link(books, contact=PHONE)
    req = link.reload()
    assert (req.contact_kind, req.signer_contact) == ("phone", "+821000001001")
    assert signing.mask_contact("phone", req.signer_contact) != req.signer_contact
    assert inbox("01000001001")


@pytest.mark.parametrize("contact", ["", "not-a-contact", "kim@", "12345"])
def test_bad_contact_is_rejected(books: Books, contact: str) -> None:
    doc = books.issue()
    with with_tenant(books.hanbit), pytest.raises(InvalidArgs):
        signing.request_signature(
            books.who(*SIGN), doc.pk, signer_name="김서명", signer_contact=contact
        )


def test_request_needs_scope_issued_document_and_a_name(books: Books) -> None:
    doc = books.issue()
    with with_tenant(books.hanbit):
        with pytest.raises(NotPermitted):
            signing.request_signature(
                books.who("documents.read"), doc.pk, signer_name="김", signer_contact=CONTACT
            )
        with pytest.raises(InvalidArgs):
            signing.request_signature(
                books.who(*SIGN), doc.pk, signer_name=" ", signer_contact=CONTACT
            )
        with pytest.raises(InvalidArgs):
            signing.request_signature(
                books.who(*SIGN), doc.pk, signer_name="김", signer_contact=CONTACT, ttl_days=31
            )
        Document.objects.filter(pk=doc.pk).update(status="draft")
        with pytest.raises(DocumentConflict):
            signing.request_signature(
                books.who(*SIGN), doc.pk, signer_name="김", signer_contact=CONTACT
            )


def test_other_tenant_cannot_request_for_my_document(books: Books) -> None:
    doc = books.issue()
    with with_tenant(books.dasom), pytest.raises(NotFound):
        signing.request_signature(
            books.who(*SIGN, tenant=books.dasom),
            doc.pk,
            signer_name="김",
            signer_contact=CONTACT,
        )


def test_a_new_request_invalidates_the_older_open_one(books: Books) -> None:
    doc = books.issue()
    first = request_link(books, doc)
    second = request_link(books, doc, contact="lee@example.com")
    assert first.reload().status == "expired" and second.reload().status == "sent"
    with with_tenant(books.hanbit), pytest.raises(DocumentConflict) as error:
        signing.link_info(first.token)
    assert reason(error) == "closed"


# --- 판 결속 ---


def test_reissue_makes_old_requests_invalid(books: Books) -> None:
    doc = books.issue()
    link = request_link(books, doc)
    with with_tenant(books.hanbit):
        again = service.reissue(books.who(*SIGN, "documents.issue"), doc.pk)
    assert again.revision == doc.revision + 1 and again.number == doc.number
    assert link.reload().status == "expired"
    with with_tenant(books.hanbit), pytest.raises(DocumentConflict) as error:
        signing.link_info(link.token)
    assert reason(error) == "closed"


def test_stale_request_is_refused_even_if_the_status_is_still_open(books: Books) -> None:
    doc = books.issue()
    link = request_link(books, doc)
    with with_tenant(books.hanbit):
        Document.objects.filter(pk=doc.pk).update(sha256="0" * 64)
        with pytest.raises(DocumentConflict) as error:
            signing.link_info(link.token)
    assert reason(error) == "stale" and link.reload().status == "expired"


def test_void_expires_open_requests(books: Books) -> None:
    doc = books.issue()
    link = request_link(books, doc)
    with with_tenant(books.hanbit):
        service.void(books.who("documents.void", "documents.read"), doc.pk, "오발행")
    assert link.reload().status == "expired"


def _expire_audits(books: Books, link: Link) -> int:
    return AuditEvent.objects.filter(
        tenant_id=books.hanbit.pk, target_id=link.request.pk, action="documents.sign.expire"
    ).count()


def test_every_way_to_expire_a_request_leaves_an_audit_row(books: Books) -> None:
    """요청 교체·재발행·무효로 만료돼도 기한 만료처럼 감사 변경 기록이 남는다."""
    doc = books.issue()
    replaced = request_link(books, doc)
    request_link(books, doc)  # 같은 문서에 새 요청 — 앞의 요청은 만료
    assert replaced.reload().status == "expired" and _expire_audits(books, replaced) == 1
    reissued = request_link(books, doc)
    with with_tenant(books.hanbit):
        again = service.reissue(books.who(*SIGN, "documents.issue"), doc.pk)
    assert reissued.reload().status == "expired" and _expire_audits(books, reissued) == 1
    voided = request_link(books, again)
    with with_tenant(books.hanbit):
        service.void(books.who("documents.void", "documents.read"), doc.pk, "오발행")
    assert voided.reload().status == "expired" and _expire_audits(books, voided) == 1
    with with_tenant(books.hanbit):  # 만료된 요청의 링크 메시지는 본문을 지운다
        links = Message.objects.filter(
            related_id=replaced.request.pk, template__key__startswith="documents.sign.link"
        )
        assert links.exists() and all(m.body == "" and m.vars == {} for m in links)


def test_link_expires_with_the_clock(books: Books) -> None:
    link = request_link(books, ttl_days=1)
    books.clock.advance(86400 + 1)
    with with_tenant(books.hanbit), pytest.raises(DocumentConflict) as error:
        signing.link_info(link.token)
    assert reason(error) == "expired" and link.reload().status == "expired"


# --- 연락처 코드 ---


def test_code_flow_gives_access_once_and_the_code_is_single_use(books: Books) -> None:
    link = request_link(books)
    with with_tenant(books.hanbit):
        code = link.code()
        got = signing.verify_code(link.token, code)
        assert got.token and link.reload().code_hash == ""
        with pytest.raises(DocumentConflict) as error:
            signing.verify_code(link.token, code)
    assert reason(error) == "no_code"


def test_wrong_code_five_times_locks_the_request_for_good(books: Books) -> None:
    link = request_link(books)
    with with_tenant(books.hanbit):
        right = link.code()
        wrong = "000000" if right != "000000" else "111111"
        for _ in range(4):
            with pytest.raises(InvalidArgs):
                signing.verify_code(link.token, wrong)
        with pytest.raises(DocumentConflict) as error:
            signing.verify_code(link.token, wrong)
        assert reason(error) == "locked" and link.reload().status == "locked"
        # 맞는 코드·재발송도 이미 늦었다
        with pytest.raises(DocumentConflict):
            signing.verify_code(link.token, right)
        with pytest.raises(DocumentConflict):
            signing.send_code(link.token)


def test_code_expires_after_five_minutes(books: Books) -> None:
    link = request_link(books)
    with with_tenant(books.hanbit):
        code = link.code()
        books.clock.advance(5 * 60 + 1)
        with pytest.raises(DocumentConflict) as error:
            signing.verify_code(link.token, code)
    assert reason(error) == "no_code"


def test_resend_is_limited_to_three_per_hour(books: Books) -> None:
    link = request_link(books)
    with with_tenant(books.hanbit):
        for n in range(3):
            assert signing.send_code(link.token).remaining == 2 - n
            books.clock.advance(1)
        with pytest.raises(DocumentConflict) as error:
            signing.send_code(link.token)
        assert reason(error) == "rate_limited"
        books.clock.advance(3600)
        assert signing.send_code(link.token).remaining == 2


def test_code_must_be_six_digits(books: Books) -> None:
    link = request_link(books)
    with with_tenant(books.hanbit):
        link.code()
        for bad in ("", "12345", "1234567", "abcdef"):
            with pytest.raises(InvalidArgs):
                signing.verify_code(link.token, bad)
        assert link.reload().code_failures == 0  # 모양이 틀린 입력은 횟수를 쓰지 않는다


# --- 열람·동의·서명 ---


def test_signing_needs_the_code_check_and_the_document_view_first(books: Books) -> None:
    link = request_link(books)
    with with_tenant(books.hanbit):
        with pytest.raises(NotPermitted):
            signing.serve_document(link.token, "")
        access = link.access()
        with pytest.raises(NotPermitted):
            signing.serve_document(link.token, access + "x")
        with pytest.raises(DocumentConflict) as error:
            signing.sign(
                link.token,
                access,
                method="typed",
                consent_accepted=True,
                consent_version=signing.CONSENT_VERSION,
                typed_name="김서명",
            )
        assert reason(error) == "not_viewed"
        data = signing.serve_document(link.token, access)
    assert hashlib.sha256(data).hexdigest() == link.request.document_sha256
    assert link.reload().status == "viewed"


def test_access_expires_after_thirty_minutes(books: Books) -> None:
    link = request_link(books)
    access = link.access()
    books.clock.advance(30 * 60 + 1)
    with with_tenant(books.hanbit), pytest.raises(NotPermitted):
        signing.serve_document(link.token, access)


@pytest.mark.parametrize(
    "over",
    [
        {"consent_accepted": False},
        {"consent_accepted": "true"},
        {"consent_version": "0"},
        {"method": "scan"},
        {"typed_name": " "},
        {"method": "draw", "image": ""},
        {"method": "draw", "image": "bm90LWEtcG5n"},  # PNG 가 아닌 바이트
        {"method": "draw", "image": "***"},
    ],
)
def test_sign_rejects_missing_consent_and_bad_input(books: Books, over: dict[str, object]) -> None:
    link = request_link(books)
    access = link.viewed()
    with pytest.raises(InvalidArgs):
        sign_it(link, access, **over)
    assert link.reload().status == "viewed"
    with with_tenant(books.hanbit):
        assert not Signature.objects.exists()
        assert books.docs()[0].status == "issued"


def test_typed_signature_signs_the_document_and_leaves_evidence(books: Books) -> None:
    doc = books.issue()
    link = request_link(books, doc)
    access = link.viewed()
    done = sign_it(link, access)
    assert done.completed
    req = link.reload()
    with with_tenant(books.hanbit):
        sig = Signature.objects.get(request_id=req.pk)
        document = Document.objects.get(pk=doc.pk)
        assert (req.status, document.status) == ("signed", "signed")
        assert (sig.document_sha256, sig.method, sig.typed_name) == (
            req.document_sha256,
            "typed",
            "김서명",
        )
        assert (sig.consent_version, sig.ip) == (signing.CONSENT_VERSION, "203.0.113.7")
        assert sig.consent_text == signing.CONSENT_TEXT and sig.contact_verified_at is not None
        assert sig.image is None
        # 한 번 서명하면 끝 — 같은 증표로 다시 못 한다
        with pytest.raises(DocumentConflict):
            signing.sign(
                link.token,
                access,
                method="typed",
                consent_accepted=True,
                consent_version=signing.CONSENT_VERSION,
                typed_name="다시",
            )


def test_drawn_signature_keeps_the_image_in_storage(books: Books) -> None:
    link = request_link(books)
    access = link.viewed()
    sign_it(link, access, method="draw", image=PNG_B64, typed_name="")
    with with_tenant(books.hanbit):
        sig = Signature.objects.get(request_id=link.request.pk)
        assert sig.image is not None and sig.image.content_type == "image/png"
        assert storage.read_bytes(sig.image).startswith(b"\x89PNG")


def test_second_open_request_cannot_sign_after_the_first_signed(books: Books) -> None:
    doc = books.issue()
    first = request_link(books, doc)
    access = first.viewed()
    sign_it(first, access)
    with with_tenant(books.hanbit), pytest.raises(DocumentConflict):
        signing.request_signature(
            books.who(*SIGN), doc.pk, signer_name="이", signer_contact="lee@example.com"
        )


def test_decline_closes_the_request_and_keeps_the_document_issued(books: Books) -> None:
    doc = books.issue()
    link = request_link(books, doc)
    access = link.access()
    with with_tenant(books.hanbit):
        signing.decline(link.token, access)
        assert link.reload().status == "declined"
        assert Document.objects.get(pk=doc.pk).status == "issued"
        with pytest.raises(DocumentConflict):
            signing.send_code(link.token)


# --- 완료본·교부 ---


def test_completed_pdf_is_original_plus_pages_and_is_delivered_once(books: Books) -> None:
    doc = books.issue()
    link = request_link(books, doc)
    sign_it(link, link.viewed())
    worker()
    req = link.reload()
    assert req.completed_file_id and req.completed_sha256 and req.delivered_at is not None
    with with_tenant(books.hanbit):
        data = storage.read_bytes(storage.get_file(books.who(*SIGN), req.completed_file_id))
        original = storage.read_bytes(storage.get_file(books.who(*SIGN), str(doc.file_id)))
        assert hashlib.sha256(data).hexdigest() == req.completed_sha256
        assert signing.complete(req.pk) is False and signing.deliver(req.pk) is False
        import io

        from pypdf import PdfReader

        # 가짜 렌더러는 서명 쪽·증적 쪽을 한 쪽으로 낸다(진짜는 두 쪽)
        assert (
            len(PdfReader(io.BytesIO(data)).pages) == len(PdfReader(io.BytesIO(original)).pages) + 1
        )
    mails = inbox(CONTACT)
    assert [m for m in mails if "완료본" in m.subject].__len__() == 1
    assert "/completed/" in mails[-1].body


def test_audit_chain_records_each_step_without_personal_data(books: Books) -> None:
    link = request_link(books)
    sign_it(link, link.viewed())
    worker()
    with with_tenant(books.hanbit):
        rows = list(
            AuditEvent.objects.filter(target_type=signing.AUDIT_TARGET).order_by("chain_seq")
        )
    actions = [r.action for r in rows]
    assert actions == [
        "documents.sign.requested",
        "documents.sign.code_sent",
        "documents.sign.code_verified",
        "documents.sign.viewed",
        "documents.sign.signed",
        "documents.sign.completed",
        "documents.sign.delivered",
    ]
    dump = " ".join(str(r.changes) + str(r.meta) for r in rows)
    for secret in (CONTACT, "김서명", link.token.split(".")[-1], "203.0.113.7"):
        assert secret not in dump


def test_failed_completion_is_resumed_by_the_sweep(
    books: Books, monkeypatch: pytest.MonkeyPatch
) -> None:
    link = request_link(books)
    access = link.viewed()
    from sandcorp_kit.documents import render
    from sandcorp_kit.documents.errors import RenderFailed

    def broken(*args: object, **kwargs: object) -> object:
        raise RenderFailed("crashed")

    with monkeypatch.context() as patch:
        patch.setattr(render, "render", broken)
        done = sign_it(link, access)
    assert done.completed is False
    req = link.reload()
    assert (req.status, req.completed_file_id, req.complete_attempts) == ("signed", None, 1)
    with with_tenant(books.hanbit):
        report = signing.sweep()
        assert report.completed == 1
    worker()
    assert link.reload().delivered_at is not None


def test_completion_gives_up_after_the_attempt_limit(
    books: Books, monkeypatch: pytest.MonkeyPatch
) -> None:
    link = request_link(books)
    access = link.viewed()
    from sandcorp_kit.documents import render
    from sandcorp_kit.documents.errors import RenderFailed

    def broken(*args: object, **kwargs: object) -> object:
        raise RenderFailed("crashed")

    monkeypatch.setattr(render, "render", broken)
    sign_it(link, access)
    with with_tenant(books.hanbit):
        for _ in range(signing.MAX_COMPLETE_ATTEMPTS):
            signing.sweep()
        report = signing.sweep()
    assert report.stuck == 1 and report.completed == 0
    assert link.reload().complete_attempts == signing.MAX_COMPLETE_ATTEMPTS


def test_download_link_works_for_thirty_days_and_counts(books: Books) -> None:
    link = request_link(books)
    sign_it(link, link.viewed())
    worker()
    from tests.documents_sign_helpers import DONE

    token = DONE.search(inbox(CONTACT)[-1].body).group(1)  # type: ignore[union-attr]
    with with_tenant(books.hanbit):
        data, name = signing.completed_bytes(token)
        assert data.startswith(b"%PDF") and name.endswith("-signed.pdf")
        assert link.reload().downloads == 1
        books.clock.advance(30 * 86400 + 1)
        with pytest.raises(NotFound):
            signing.completed_bytes(token)
        # 서명 링크 토큰으로는 완료본을 못 받는다(목적이 다르다)
        with pytest.raises(NotFound):
            signing.completed_bytes(link.token)


def test_tampered_original_is_refused_before_signing_and_completing(books: Books) -> None:
    doc = books.issue()
    link = request_link(books, doc)
    access = link.access()
    with with_tenant(books.hanbit):
        stored = StoredFile.objects.get(pk=doc.file_id)
        slots.backend.resolve().put(stored.key, [b"%PDF-tampered"], "application/pdf")
        with pytest.raises(DocumentConflict) as error:
            signing.serve_document(link.token, access)
    assert reason(error) == "tampered"


# --- 알림 본문 비우기·비밀 ---


def test_messages_with_links_and_codes_are_scrubbed_when_the_request_ends(books: Books) -> None:
    link = request_link(books)
    worker()
    code = link.code()
    with with_tenant(books.hanbit):
        signing.verify_code(link.token, code)
        codes = Message.objects.filter(template__key__startswith="documents.sign.code")
        assert codes.count() == 1 and all(m.body == "" and m.vars == {} for m in codes)
        # 링크는 아직 열린 요청이라 남아 있다
        links = Message.objects.filter(template__key__startswith="documents.sign.link")
        assert all(link.token in m.body for m in links)
    sign_it(link, link.viewed())
    with with_tenant(books.hanbit):
        links = Message.objects.filter(template__key__startswith="documents.sign.link")
        assert all(m.body == "" and m.vars == {} for m in links)


def test_secrets_never_reach_logs_or_repr(books: Books, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    link = request_link(books)
    code = link.code()
    with with_tenant(books.hanbit):
        access = signing.verify_code(link.token, code).token
        signing.serve_document(link.token, access)
    sign_it(link, access)
    secret = link.token.split(".")[-1]
    with with_tenant(books.hanbit):
        text = caplog.text + repr(link.reload()) + repr(Signature.objects.first())
    assert secret not in text and code not in text and "김서명" not in text and CONTACT not in text


def test_other_tenant_row_does_not_open_with_my_token(books: Books) -> None:
    link = request_link(books)
    with with_tenant(books.dasom), pytest.raises(NotFound):
        signing.link_info(link.token)  # 문맥이 다른 테넌트면 같은 NotFound


@pytest.mark.parametrize("token", ["", "x", "a.b.c", "." * 60, "A" * 300])
def test_malformed_tokens_are_the_same_not_found(books: Books, token: str) -> None:
    with pytest.raises(NotFound):
        signing.link_info(token)


def test_wrong_secret_with_real_ids_is_not_found(books: Books) -> None:
    link = request_link(books)
    head = link.token.rsplit(".", 1)[0]
    with pytest.raises(NotFound):
        signing.link_info(f"{head}.{'A' * 43}")


def test_other_issuer_scopes_do_not_open_signing(books: Books) -> None:
    doc = books.issue()
    with with_tenant(books.hanbit), pytest.raises(NotPermitted):
        signing.request_signature(
            books.who("documents.issue"), doc.pk, signer_name="김", signer_contact=CONTACT
        )


def test_signing_needs_the_audit_chain(books: Books, settings: object) -> None:
    from django.test import override_settings

    doc = books.issue()
    conf = {
        **__import__("django.conf", fromlist=["settings"]).settings.SANDCORP_KIT,
        "AUDIT": {"HASH_CHAIN": False},
    }
    with (
        override_settings(SANDCORP_KIT=conf),
        with_tenant(books.hanbit),
        pytest.raises(FeatureUnavailable),
    ):
        signing.request_signature(
            books.who(*SIGN), doc.pk, signer_name="김", signer_contact=CONTACT
        )


def test_sweep_expires_old_requests_and_reports(books: Books) -> None:
    link = request_link(books, ttl_days=1)
    books.clock.advance(2 * 86400)
    with with_tenant(books.hanbit):
        report = signing.sweep()
        assert report.expired == 1
        assert SignRequest.objects.get(pk=link.request.pk).status == "expired"
        assert signing.sweep().expired == 0
