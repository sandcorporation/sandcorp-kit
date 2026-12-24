"""전자서명 입구 — 발행자 HTTP·서명자 HTTP·관리 명령·주기 작업·설정 점검·앱 등록.

규칙은 서비스(`test_documents_signing.py`)에 있고, 여기서는 모든 입구가 같은 규칙을 지나는지 본다:
인증·스코프·테넌트 격리·토큰 모양·응답 머리·실패 응답에 비밀이 없음.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from contextlib import ExitStack
from datetime import UTC, datetime
from io import StringIO

import pytest
from django.conf import settings
from django.core.management import CommandError, call_command
from django.db import models, transaction
from django.test import Client, override_settings

from sandcorp_kit.audit import retention
from sandcorp_kit.audit.models import AuditEvent
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.documents import checks, signing
from sandcorp_kit.documents.models import SignRequest
from sandcorp_kit.jobs.registry import JOBS, JobContext
from sandcorp_kit.storage import slots
from sandcorp_kit.storage.models import StoredFile
from sandcorp_kit.storage.policy import registered
from tests.documents_helpers import Books, open_books
from tests.documents_sign_helpers import (
    CONTACT,
    DONE,
    PNG_B64,
    Link,
    inbox,
    phone_is_fake,
    request_link,
    worker,
)
from tests.people import login, member

pytestmark = pytest.mark.django_db

HANBIT = {"X-Tenant": "hanbit"}
DASOM = {"X-Tenant": "dasom"}
BASE = "/kit/documents"


@pytest.fixture
def books() -> Iterator[Books]:
    with ExitStack() as stack:
        stack.enter_context(phone_is_fake())
        yield open_books(stack)


def post(client: Client, path: str, data: object = None, **headers: str) -> object:
    return client.post(path, data=data or {}, content_type="application/json", headers=headers)


def sign_path(token: str, tail: str = "") -> str:
    return f"{BASE}/sign/{token}{tail}"


def walk(link: Link, client: Client) -> dict[str, str]:
    """HTTP 만으로 코드 확인·열람까지(서명자 화면의 앞 두 걸음)."""
    code = link.code(client)
    got = post(client, sign_path(link.token, "/verify"), {"code": code})
    assert got.status_code == 200  # type: ignore[attr-defined]
    access = {"X-Sign-Access": got.json()["access"]}  # type: ignore[attr-defined]
    doc = client.get(sign_path(link.token, "/document"), headers=access)
    assert doc.status_code == 200 and doc["Content-Type"] == "application/pdf"
    return access


# --- 발행자 HTTP ---


def test_issuer_creates_lists_reads_and_gets_the_completed_url(books: Books) -> None:
    admin = login(member(books.hanbit, "owner", "admin"))
    doc = books.issue()
    made = post(
        admin,
        f"{BASE}/documents/{doc.pk}/sign-requests",
        {"signer_name": "김서명", "signer_contact": CONTACT},
        **HANBIT,
    )
    assert made.status_code == 201  # type: ignore[attr-defined]
    body = made.json()  # type: ignore[attr-defined]
    assert body["status"] == "sent" and body["document_sha256"] == doc.sha256
    assert CONTACT not in json.dumps(body) and body["contact_hint"] != CONTACT
    assert not {"token", "token_hash", "code_hash", "access_hash"} & body.keys()
    listed = admin.get(f"{BASE}/documents/{doc.pk}/sign-requests", headers=HANBIT).json()
    assert [r["id"] for r in listed["sign_requests"]] == [body["id"]]
    assert (
        admin.get(f"{BASE}/sign-requests/{body['id']}", headers=HANBIT).json()["id"] == body["id"]
    )
    pending = admin.get(f"{BASE}/sign-requests/{body['id']}/completed", headers=HANBIT)
    assert pending.status_code == 409 and pending.json()["reason"] == "state"


def test_signer_name_is_masked_in_every_issuer_response(books: Books) -> None:
    """이름도 연락처처럼 가린 힌트만 — 읽기만 되는 직원에게도 원문이 가지 않는다."""
    admin = login(member(books.hanbit, "owner", "admin"))
    reader = login(member(books.hanbit, "reader", "staff"))
    doc = books.issue()
    made = post(
        admin,
        f"{BASE}/documents/{doc.pk}/sign-requests",
        {"signer_name": "김서명", "signer_contact": CONTACT},
        **HANBIT,
    ).json()  # type: ignore[attr-defined]
    listed = reader.get(f"{BASE}/documents/{doc.pk}/sign-requests", headers=HANBIT).json()
    one = reader.get(f"{BASE}/sign-requests/{made['id']}", headers=HANBIT).json()
    for body in (made, one, *listed["sign_requests"]):
        assert body["signer_name"] == "김*명"
        assert "김서명" not in json.dumps(body, ensure_ascii=False)


def test_issuer_denials(books: Books) -> None:
    doc = books.issue()
    path = f"{BASE}/documents/{doc.pk}/sign-requests"
    data = {"signer_name": "김", "signer_contact": CONTACT}
    anonymous, staff = Client(), login(member(books.hanbit, "kang", "staff"))
    outsider = login(member(books.dasom, "ghost", "admin"))
    admin = login(member(books.hanbit, "owner", "admin"))
    assert post(anonymous, path, data, **HANBIT).status_code == 401  # type: ignore[attr-defined]
    assert post(staff, path, data, **HANBIT).status_code == 403  # type: ignore[attr-defined]
    assert post(outsider, path, data, **DASOM).status_code == 404  # type: ignore[attr-defined]
    assert anonymous.get(path, headers=HANBIT).status_code == 401
    assert staff.get(f"{BASE}/sign-requests/nope", headers=HANBIT).status_code == 404
    bad = [
        {"signer_name": "", "signer_contact": CONTACT},
        {"signer_name": "김", "signer_contact": "nope"},
        {"signer_name": "김", "signer_contact": CONTACT, "ttl_days": True},
        {"signer_name": "김", "signer_contact": CONTACT, "ttl_days": 99},
    ]
    for item in bad:
        assert post(admin, path, item, **HANBIT).status_code == 400, item  # type: ignore[attr-defined]
    raw = admin.post(path, data="not json", content_type="application/json", headers=HANBIT)
    assert raw.status_code == 400
    assert admin.delete(path, headers=HANBIT).status_code == 405
    with with_tenant(books.hanbit):
        assert not SignRequest.objects.exists()


def test_issuer_cannot_read_other_tenants_request(books: Books) -> None:
    link = request_link(books)
    outsider = login(member(books.dasom, "ghost", "admin"))
    assert outsider.get(f"{BASE}/sign-requests/{link.request.pk}", headers=DASOM).status_code == 404


# --- 서명자 HTTP ---


def test_signer_flow_over_http_ends_with_the_completed_pdf(books: Books) -> None:
    link = request_link(books)
    signer = Client(enforce_csrf_checks=True)  # 로그인 없는 입구 — CSRF 쿠키가 없다
    info = signer.get(sign_path(link.token))
    assert info.status_code == 200
    assert info["Cache-Control"] == "no-store" and info["Referrer-Policy"] == "no-referrer"
    assert info.json()["consent_text"] == signing.CONSENT_TEXT
    assert CONTACT not in info.content.decode() and link.token not in info.content.decode()
    access = walk(link, signer)
    done = post(
        signer,
        sign_path(link.token, "/sign"),
        {
            "method": "draw",
            "image": PNG_B64,
            "consent": True,
            "consent_version": signing.CONSENT_VERSION,
        },
        **access,
    )
    assert done.status_code == 200, done.content  # type: ignore[attr-defined]
    assert done.json()["completed"] is True  # type: ignore[attr-defined]
    worker()
    got = DONE.search(inbox(CONTACT)[-1].body)
    assert got is not None
    pdf = signer.get(f"{BASE}/completed/{got.group(1)}")
    assert pdf.status_code == 200 and pdf["Content-Type"] == "application/pdf"
    assert pdf["Cache-Control"] == "no-store" and pdf.content.startswith(b"%PDF")
    # 발행자는 완료본 서명 주소를 받는다
    admin = login(member(books.hanbit, "owner", "admin"))
    url = admin.get(f"{BASE}/sign-requests/{link.request.pk}/completed", headers=HANBIT)
    assert url.status_code == 200 and url.json()["url"]


def test_signer_denials_look_the_same_for_every_bad_link(books: Books) -> None:
    link = request_link(books)
    head = link.token.rsplit(".", 1)[0]
    bad = [
        "x",
        "a.b.c",
        f"{head}.{'A' * 43}",
        link.token[:-1] + ("A" if link.token[-1] != "A" else "B"),
    ]
    client = Client()
    seen = set()
    for token in bad:
        for method, tail in (
            ("get", ""),
            ("post", "/code"),
            ("get", "/page"),
            ("get", "/document"),
        ):
            got = getattr(client, method)(sign_path(token, tail))
            assert got.status_code == 404, (token, tail)
            seen.add(got.content)
    assert len(seen) == 1  # 어떤 부분이 틀렸는지 알려 주지 않는다
    assert client.get(f"{BASE}/completed/{link.token}").status_code == 404  # 목적이 다른 토큰


def test_link_of_one_academy_is_not_found_on_anothers_address(books: Books) -> None:
    link = request_link(books)
    client = Client()
    assert client.get(sign_path(link.token), headers=DASOM).status_code == 404
    assert client.get(sign_path(link.token), headers=HANBIT).status_code == 200


def test_signer_needs_the_access_header_for_document_and_sign(books: Books) -> None:
    link = request_link(books)
    client = Client()
    link.access()  # 코드를 확인했어도 증표는 응답으로만 준다
    assert client.get(sign_path(link.token, "/document")).status_code == 403
    assert (
        client.get(sign_path(link.token, "/document"), headers={"X-Sign-Access": "x"}).status_code
        == 403
    )
    body = {"method": "typed", "typed_name": "김", "consent": True, "consent_version": "1"}
    assert post(client, sign_path(link.token, "/sign"), body).status_code == 403  # type: ignore[attr-defined]
    assert post(client, sign_path(link.token, "/decline")).status_code == 403  # type: ignore[attr-defined]


def test_wrong_codes_lock_the_link_over_http(books: Books) -> None:
    link = request_link(books)
    client = Client()
    link.code(client)
    codes = [
        post(client, sign_path(link.token, "/verify"), {"code": "000000"}).status_code  # type: ignore[attr-defined]
        for _ in range(5)
    ]
    assert codes[:4] == [400] * 4 and codes[4] == 409
    after = client.get(sign_path(link.token))
    assert after.status_code == 409 and after.json()["reason"] == "closed"


def test_resend_limit_over_http(books: Books) -> None:
    link = request_link(books)
    client = Client()
    got = [post(client, sign_path(link.token, "/code")).status_code for _ in range(4)]  # type: ignore[attr-defined]
    assert got == [200, 200, 200, 409]


def test_sign_over_http_rejects_missing_consent_and_methods(books: Books) -> None:
    link = request_link(books)
    client = Client()
    access = walk(link, client)
    base = {"method": "typed", "typed_name": "김", "consent_version": signing.CONSENT_VERSION}
    for extra in ({}, {"consent": False}, {"consent": "yes"}):
        got = post(client, sign_path(link.token, "/sign"), {**base, **extra}, **access)
        assert got.status_code == 400, extra  # type: ignore[attr-defined]
    assert client.get(sign_path(link.token, "/sign"), headers=access).status_code == 405
    assert client.post(sign_path(link.token, "/document"), headers=access).status_code == 405
    assert link.reload().status == "viewed"


def test_decline_over_http(books: Books) -> None:
    link = request_link(books)
    client = Client()
    code = link.code(client)
    got = post(client, sign_path(link.token, "/verify"), {"code": code})
    access = {"X-Sign-Access": got.json()["access"]}  # type: ignore[attr-defined]
    assert post(client, sign_path(link.token, "/decline"), **access).status_code == 200  # type: ignore[attr-defined]
    assert link.reload().status == "declined"
    assert client.get(sign_path(link.token)).status_code == 409


def test_page_is_served_only_for_a_live_link_and_never_echoes_the_token(books: Books) -> None:
    link = request_link(books)
    client = Client()
    page = client.get(sign_path(link.token, "/page"))
    assert page.status_code == 200 and page["Content-Type"].startswith("text/html")
    assert "default-src 'none'" in page["Content-Security-Policy"]
    assert "unsafe-eval" not in page["Content-Security-Policy"]
    assert page["Cache-Control"] == "no-store" and page["X-Robots-Tag"] == "noindex"
    assert link.token not in page.content.decode() and CONTACT not in page.content.decode()
    books.clock.advance(8 * 86400)
    assert client.get(sign_path(link.token, "/page")).status_code == 409


def test_security_log_records_bad_links_without_the_secret(books: Books) -> None:
    link = request_link(books)
    Client().get(sign_path(link.token[:-1] + ("A" if link.token[-1] != "A" else "B")))
    rows = list(AuditEvent.objects.filter(action=signing.SECURITY_ACTION))
    assert rows and all(r.result == "denied" for r in rows)
    assert link.token.split(".")[-1] not in " ".join(str(r.meta) for r in rows)


# --- 관리 명령·주기 작업 ---


def finished(books: Books) -> tuple[Link, bytes]:
    link = request_link(books)
    code = link.code()
    with with_tenant(books.hanbit):
        access = signing.verify_code(link.token, code).token
        signing.serve_document(link.token, access)
        signing.sign(
            link.token,
            access,
            method="typed",
            consent_accepted=True,
            consent_version=signing.CONSENT_VERSION,
            typed_name="김서명",
        )
    worker()
    got = DONE.search(inbox(CONTACT)[-1].body)
    assert got is not None
    with with_tenant(books.hanbit):
        data, _ = signing.completed_bytes(got.group(1))
    return link, data


def verify(tmp_path: object, data: bytes, *args: str) -> str:
    path = tmp_path / "done.pdf"  # type: ignore[operator]
    path.write_bytes(data)
    out = StringIO()
    call_command("kit_documents", "verify", str(path), *args, stdout=out)
    return out.getvalue()


def test_verify_passes_for_the_real_completed_pdf_and_states_the_limits(
    books: Books, tmp_path: object
) -> None:
    link, data = finished(books)
    out = verify(tmp_path, data)
    assert "결과: 통과" in out and "FAIL" not in out
    assert "실명 신원을 확인한 것이 아니며" in out
    assert (
        verify(tmp_path, data, "--request", link.request.pk, "--tenant", "hanbit").count("ok ") == 7
    )


def test_verify_fails_for_an_edited_file(books: Books, tmp_path: object) -> None:
    link, data = finished(books)
    with pytest.raises(CommandError) as error:
        verify(tmp_path, data + b"\n% edited", "--request", link.request.pk)
    assert error.value.returncode == 1
    with pytest.raises(CommandError):
        verify(tmp_path, b"%PDF-1.4 unknown")  # 기록에 없는 파일


def test_verify_fails_when_the_kept_original_changed(books: Books, tmp_path: object) -> None:
    link, data = finished(books)
    with with_tenant(books.hanbit):
        doc = link.reload().document
        stored = StoredFile.objects.get(pk=doc.file_id)
        slots.backend.resolve().put(stored.key, [b"%PDF-edited"], "application/pdf")
    out = StringIO()
    path = tmp_path / "done.pdf"  # type: ignore[operator]
    path.write_bytes(data)
    with pytest.raises(CommandError):
        call_command("kit_documents", "verify", str(path), stdout=out)
    assert "FAIL 원본 해시" in out.getvalue()


def test_verify_fails_when_the_audit_chain_is_cut(books: Books, tmp_path: object) -> None:
    _, data = finished(books)
    with with_tenant(books.hanbit):
        models.QuerySet.delete(AuditEvent.objects.filter(action="documents.sign.signed"))
    out = StringIO()
    path = tmp_path / "done.pdf"  # type: ignore[operator]
    path.write_bytes(data)
    with pytest.raises(CommandError):
        call_command("kit_documents", "verify", str(path), stdout=out)
    assert "FAIL 감사 기록: documents.sign.signed" in out.getvalue()
    assert "FAIL 감사 해시 사슬" in out.getvalue()


def test_verify_still_passes_after_the_audit_rows_outlived_their_retention(
    books: Books, tmp_path: object
) -> None:
    _, data = finished(books)
    audit = {"HASH_CHAIN": True, "RETENTION": "365d"}
    with override_settings(SANDCORP_KIT={**settings.SANDCORP_KIT, "AUDIT": audit}):
        books.clock.advance(364 * 86400)
        # 보관 기간 안의 기록이 빠지면 여전히 실패다.
        savepoint = transaction.savepoint()
        models.QuerySet.delete(AuditEvent.objects.filter(action="documents.sign.signed"))
        with pytest.raises(CommandError):
            verify(tmp_path, data)
        transaction.savepoint_rollback(savepoint)

        books.clock.advance(2 * 86400)
        assert retention.purge_expired().removed > 0
        assert not AuditEvent.objects.filter(action__startswith="documents.sign.").exists()

        out = verify(tmp_path, data)
    assert "결과: 통과" in out
    assert "감사 기록: 보관 기간이 지나 지워져 확인하지 않음" in out


def test_verify_needs_a_readable_file() -> None:
    with pytest.raises(CommandError):
        call_command("kit_documents", "verify", "/no/such/file.pdf", stdout=StringIO())


def test_sweep_command_and_job(books: Books) -> None:
    link = request_link(books, ttl_days=1)
    books.clock.advance(2 * 86400)
    out = StringIO()
    call_command("kit_documents", "sweep", "--tenant", "dasom", stdout=out)
    assert "dasom: 만료 0" in out.getvalue() and link.reload().status == "sent"
    call_command("kit_documents", "sweep", stdout=out)
    assert "hanbit: 만료 1" in out.getvalue() and link.reload().status == "expired"
    from sandcorp_kit.documents.jobs import sweep_signing

    assert JOBS["documents.sign.sweep"].scope == "tenant"
    run = JobContext("documents.sign.sweep", books.hanbit, datetime(2026, 12, 2, tzinfo=UTC), 1)
    with with_tenant(books.hanbit):
        assert sweep_signing(run) == {
            "expired": 0,
            "completed": 0,
            "delivered": 0,
            "scrubbed": 0,
            "stuck": 0,
        }


# --- 설정 점검·앱 등록 ---


def test_app_registers_the_signature_purpose() -> None:
    found = registered(signing.SIGNATURE_PURPOSE)
    assert found is not None and found.content_types == {"image/png"}
    assert (found.write_scope, found.read_scope) == ("documents.sign", "documents.read")


def test_signing_checks_warn_about_each_missing_piece(monkeypatch: pytest.MonkeyPatch) -> None:
    from django.test import override_settings

    assert checks.check_documents() == []
    with override_settings(SANDCORP_KIT={"TENANCY": "multi", "TESTING": True}):
        ids = [m.id for m in checks.check_documents()]
    assert ids == ["kit_documents.W003", "kit_documents.W004"]
    monkeypatch.setattr("django.apps.apps.is_installed", lambda name: name != "sandcorp_kit.notify")
    assert "kit_documents.W002" in [m.id for m in checks.check_documents()]
    monkeypatch.setattr("importlib.util.find_spec", lambda name: None)
    assert "kit_documents.W005" in [m.id for m in checks.check_documents()]
