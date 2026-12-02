"""문서 서비스(spec/modules/documents.md 「발행」).

입구(HTTP `documents.http`·주기 작업·관리 명령·데모)는 모두 이 함수들을 부른다 — 권한·연번·
렌더링 경계·해시가 여기 한 자리에 있다.

발행은 세 걸음이다. ① 데이터·파일 권한을 확인하고 번호를 받아 `draft` 로 저장(테넌트 행 잠금 아래서
다음 번호 — 동시 발행에도 중복 0). ② 트랜잭션 밖에서 PDF 를 만든다(자식 프로세스,
몇 초 걸릴 수 있다). ③ PDF 를 `storage` 에 두고 조건부 UPDATE(`draft → issued`)로
해시·파일·시각을 쓴다. ②가 실패하면 `draft` 와 번호를 그대로 두고 `RenderFailed` —
같은 멱등 키로 다시 부르거나 `retry_render`·주기 작업이
이어받는다(번호가 건너뛰어도 비지 않는다: 무효 문서와 같은 취급).
"""

from __future__ import annotations

import hashlib
import json
import logging
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, timedelta

from django.db import IntegrityError, transaction
from django.db.models import F, Max, Q
from django.utils import timezone

from sandcorp_kit.core.clock import now
from sandcorp_kit.core.context import current_tenant
from sandcorp_kit.core.errors import InvalidArgs, NotFound
from sandcorp_kit.core.events import declare_event, emit
from sandcorp_kit.core.integrity import is_violation
from sandcorp_kit.core.models import Tenant
from sandcorp_kit.core.principal import Principal
from sandcorp_kit.core.scoped import scoped_update
from sandcorp_kit.core.transitions import DONE, OPEN, Edge, StateMachine
from sandcorp_kit.documents import render
from sandcorp_kit.documents.errors import DocumentConflict, RenderFailed
from sandcorp_kit.documents.models import Document
from sandcorp_kit.documents.render import FileInput
from sandcorp_kit.documents.templates import (
    DocumentTemplate,
    check_data,
    file_ids,
    find,
    format_number,
)
from sandcorp_kit.documents.templates import build_html as build_html
from sandcorp_kit.perm.check import require
from sandcorp_kit.storage import service as storage
from sandcorp_kit.storage.errors import UploadRejected
from sandcorp_kit.storage.models import StoredFile

ops = logging.getLogger("sandcorp_kit.ops")

DOCUMENT_ISSUED = declare_event("documents.document.issued")
DOCUMENT_VOIDED = declare_event("documents.document.voided")
DOCUMENT_REISSUED = declare_event("documents.document.reissued")

SCOPE_ISSUE = "documents.issue"
SCOPE_READ = "documents.read"
SCOPE_VOID = "documents.void"
PURPOSE = "documents"
IMAGE_TYPES = frozenset({"image/png", "image/jpeg", "image/gif"})
# 자동 재시도 횟수 — 넘으면 사람이 본다(`kit_documents retry --force`).
MAX_AUTO_ATTEMPTS = 5
# 발행 중인 draft 를 다른 일꾼이 건드리지 않는 시간
RETRY_AFTER = timedelta(minutes=5)

_D = Document.Status

DOCUMENTS = StateMachine(
    Document,
    kinds={_D.DRAFT: OPEN, _D.ISSUED: OPEN, _D.SIGNED: DONE, _D.VOID: DONE},
    initial={_D.DRAFT},
    edges={
        "issue": Edge({_D.DRAFT}, _D.ISSUED),
        # 같은 스냅숏을 다시 그려 새 판(해시·revision)으로 — 서명 전까지만. 옛 판의 서명 요청은 무효
        "reissue": Edge({_D.ISSUED}, _D.ISSUED),
        "sign": Edge({_D.ISSUED}, _D.SIGNED),
        "void": Edge({_D.DRAFT, _D.ISSUED}, _D.VOID),
    },
)


# --- 읽기 ---


def get_document(principal: Principal, document_id: str, *, scope: str = SCOPE_READ) -> Document:
    """문맥 테넌트의 문서. 다른 테넌트 id 는 없는 것과 같다."""
    found = Document.objects.filter(pk=document_id).first()
    if found is None:
        raise NotFound("문서가 없다")
    require(principal, scope, found)
    return found


def list_documents(
    principal: Principal, *, type: str = "", ref: str = "", limit: int = 100
) -> list[Document]:
    require(principal, SCOPE_READ)
    found = Document.objects.order_by("-created_at", "-pk")
    if type:
        found = found.filter(type=type)
    if ref:
        found = found.filter(ref=ref)
    return list(found[: max(1, min(limit, 200))])


def download_url(principal: Principal, document_id: str) -> str:
    """발행한 문서의 내려받기 주소(서명 주소, 5분). 아직 PDF 가 없거나 무효면 `DocumentConflict`."""
    found = get_document(principal, document_id)
    if found.status != _D.ISSUED or found.file_id is None:
        raise DocumentConflict("내려받을 수 있는 문서가 아니다", extra={"reason": "state"})
    return storage.download_url(principal, found.file_id)


# --- 발행 ---


def _who(principal: Principal) -> str:
    return principal.user_id or principal.sub


def _canonical(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _read_files(
    tpl: DocumentTemplate, data: Mapping[str, object], principal: Principal | None
) -> dict[str, FileInput]:
    """파일 칸의 `StoredFile` 을 자식에게 줄 바이트로. 같은 테넌트(문맥 테넌트의 행만 보인다)·ready·
    이미지여야 하고, `principal` 이 있으면 그 파일 purpose 의 읽기 권한도 본다(발행 때 한 번)."""
    found: dict[str, FileInput] = {}
    for ident in file_ids(tpl, data):
        stored = storage.get_file(principal, ident) if principal is not None else _ready_file(ident)
        if stored.status != StoredFile.Status.READY or stored.content_type not in IMAGE_TYPES:
            raise InvalidArgs("이미지 파일이 아니다", fields={"file": ["invalid"]})
        found[ident] = FileInput(stored.content_type, storage.read_bytes(stored))
    return found


def _ready_file(file_id: str) -> StoredFile:
    stored = StoredFile.objects.filter(pk=file_id).first()
    if stored is None:
        raise NotFound("파일이 없다")
    return stored


def _same_request(existing: Document, tpl: DocumentTemplate, data: Mapping[str, object]) -> bool:
    return existing.type == tpl.key and _canonical(existing.data) == _canonical(data)


def _allocate(
    principal: Principal,
    tpl: DocumentTemplate,
    data: dict[str, object],
    key: str,
    ref: str,
) -> Document:
    """멱등 키가 같은 문서가 있으면 그것을, 없으면 다음 번호로 `draft` 를 만든다."""
    tenant = current_tenant()
    try:
        with transaction.atomic():
            # 번호는 테넌트마다 한 줄로 — 최댓값 읽기와 삽입 사이에 다른 발행이 끼지 못하게
            Tenant.objects.select_for_update().filter(pk=tenant.pk).first()
            existing = Document.objects.filter(key=key).first()
            if existing is not None:
                if not _same_request(existing, tpl, data):
                    raise DocumentConflict(
                        "같은 멱등 키에 다른 문서 요청이다", extra={"reason": "key"}
                    )
                return existing
            at = now()
            year = timezone.localtime(at).year
            top = Document.objects.filter(type=tpl.key, year=year).aggregate(n=Max("seq"))["n"]
            seq = (top or 0) + 1
            created = Document(
                type=tpl.key,
                key=key,
                year=year,
                seq=seq,
                number=format_number(tpl, year, seq),
                ref=ref,
                template_version=tpl.version,
                data=data,
                status=_D.DRAFT,
                created_by=_who(principal),
                created_at=at,
            )
            DOCUMENTS.check_initial(_D.DRAFT, created)
            created.save(force_insert=True)
            return created
    except IntegrityError as error:
        if is_violation(error, Document, "kit_documents_key"):  # 잠금이 없는 DB 의 경합
            again = Document.objects.filter(key=key).first()
            if again is not None and _same_request(again, tpl, data):
                return again
            raise DocumentConflict(
                "같은 멱등 키에 다른 문서 요청이다", extra={"reason": "key"}
            ) from None
        raise DocumentConflict("문서 번호가 겹쳤다", extra={"reason": "number"}) from None


def issue(
    principal: Principal,
    type: str,
    data: object,
    *,
    key: str,
    ref: str = "",
) -> Document:
    """문서를 발행한다 — 번호를 받고 PDF 를 만들어 `issued`. 같은 `key` 의 되풀이는 같은 문서.

    렌더링이 실패하면 `RenderFailed` 이고 문서는 번호를 가진 `draft` 로 남는다(다시 부르면 이어서).
    """
    require(principal, SCOPE_ISSUE)
    if not key or len(key) > 191:
        raise InvalidArgs("멱등 키가 필요하다", fields={"key": ["required"]})
    if len(ref) > 191:
        raise InvalidArgs("ref 가 너무 길다", fields={"ref": ["too_long"]})
    tpl = find(type)
    snapshot = check_data(tpl, data)
    files = _read_files(tpl, snapshot, principal)
    doc = _allocate(principal, tpl, snapshot, key, ref)
    if doc.status == _D.VOID:
        raise DocumentConflict("무효 처리된 문서다", extra={"reason": "void"})
    if doc.status == _D.ISSUED:
        return doc
    return _finish(principal, doc, files)


def _template_of(doc: Document) -> DocumentTemplate:
    return find(doc.type, doc.template_version)


def _issued_date(doc: Document) -> date:
    return timezone.localtime(doc.created_at).date()


def _finish(principal: Principal | None, doc: Document, files: Mapping[str, FileInput]) -> Document:
    """② 렌더링 ③ 파일·해시 저장. 실패하면 `draft` 그대로(시도 횟수·이유만 기록)."""
    tpl = _template_of(doc)
    html = build_html(tpl, doc.data, number=doc.number, issued=_issued_date(doc))
    try:
        rendered = render.render(html, files)
    except RenderFailed as failure:
        _note_failure(doc, failure.reason)
        raise
    stored = storage.put_bytes(
        principal,
        PURPOSE,
        name=f"{doc.number}.pdf",
        data=rendered.pdf,
        content_type="application/pdf",
        related=f"document:{doc.pk}",
    )
    at = now()
    sha = hashlib.sha256(rendered.pdf).hexdigest()
    with transaction.atomic():
        changed = DOCUMENTS.transition(
            Document.objects,
            doc.pk,
            "issue",
            file=stored,
            sha256=sha,
            pages=rendered.pages,
            issued_at=at,
            render_error="",
        )
        if changed:
            DOCUMENTS.mirror(
                doc,
                "issue",
                file=stored,
                sha256=sha,
                pages=rendered.pages,
                issued_at=at,
                render_error="",
            )
            emit(
                DOCUMENT_ISSUED,
                payload={
                    "document": doc.pk,
                    "type": doc.type,
                    "number": doc.number,
                    "sha256": sha,
                },
                aggregate=doc,
                actor=principal,
            )
    if changed:
        return doc
    # 다른 일꾼이 먼저 발행했거나 그 사이 무효가 됐다 — 우리 파일은 버린다
    storage.discard_file(stored)
    current = Document.objects.filter(pk=doc.pk).first()
    if current is not None and current.status == _D.ISSUED:
        return current
    raise DocumentConflict("그 사이 문서 상태가 바뀌었다", extra={"reason": "state"})


def _note_failure(doc: Document, reason: str) -> None:
    scoped_update(
        Document.objects.filter(pk=doc.pk, status=_D.DRAFT),
        render_attempts=F("render_attempts") + 1,
        render_error=reason[:32],
    )
    ops.warning(
        "documents.render_failed",
        extra={"document": doc.pk, "type": doc.type, "reason": reason[:32]},
    )


# --- 다시 그리기 ---


def retry_render(principal: Principal, document_id: str) -> Document:
    """`draft`(번호는 받았고 PDF 가 없는) 문서를 다시 그린다. 이미 발행됐으면 그대로."""
    require(principal, SCOPE_ISSUE)
    doc = get_document(principal, document_id, scope=SCOPE_ISSUE)
    return _retry(principal, doc)


def _retry(principal: Principal | None, doc: Document) -> Document:
    if doc.status == _D.ISSUED:
        return doc
    if doc.status != _D.DRAFT:
        raise DocumentConflict("다시 그릴 수 없는 문서다", extra={"reason": "state"})
    tpl = _template_of(doc)
    return _finish(principal, doc, _read_files(tpl, doc.data, None))


@dataclass(frozen=True, slots=True)
class RetryReport:
    checked: int
    issued: int
    failed: int
    stuck: int


def retry_pending(*, force: bool = False, limit: int = 20) -> RetryReport:
    """문맥 테넌트의 오래된 `draft` 를 다시 그린다. `force` 가 아니면 시도 횟수 상한
    (`MAX_AUTO_ATTEMPTS`)을 넘은 것은 건드리지 않고 `stuck` 으로 센다.
    권한은 발행 때 확인했다(재시도는 서버 일)."""
    cutoff = now() - RETRY_AFTER
    waiting = Document.objects.filter(status=_D.DRAFT, created_at__lte=cutoff)
    stuck = 0 if force else waiting.filter(render_attempts__gte=MAX_AUTO_ATTEMPTS).count()
    if not force:
        waiting = waiting.filter(render_attempts__lt=MAX_AUTO_ATTEMPTS)
    checked = issued = failed = 0
    for doc in waiting.order_by("created_at", "pk")[:limit]:
        checked += 1
        try:
            _retry(None, doc)
            issued += 1
        except (RenderFailed, NotFound, InvalidArgs, UploadRejected):
            failed += 1
    return RetryReport(checked, issued, failed, stuck)


# --- 다시 발행 ---


def reissue(principal: Principal, document_id: str) -> Document:
    """서명 전 발행 문서를 같은 데이터·템플릿 판으로 다시 그려 새 판으로 바꾼다. 번호는 그대로이고
    `revision` 이 1 오르며 `sha256`·`file` 이 새 PDF 가 된다. 옛 판에 묶인 서명 요청은 모두 무효가
    된다(`signing.expire_open`). 서명을 마친 문서는 다시 발행하지 않는다(`DocumentConflict(state)`).
    렌더가 실패하면 `RenderFailed` 이고 문서는 옛 판 그대로다."""
    require(principal, SCOPE_ISSUE)
    doc = get_document(principal, document_id, scope=SCOPE_ISSUE)
    if doc.status != _D.ISSUED:
        raise DocumentConflict("다시 발행할 수 없는 문서다", extra={"reason": "state"})
    tpl = _template_of(doc)
    files = _read_files(tpl, doc.data, principal)
    html = build_html(tpl, doc.data, number=doc.number, issued=_issued_date(doc))
    rendered = render.render(html, files)
    revision = doc.revision + 1
    stored = storage.put_bytes(
        principal,
        PURPOSE,
        name=f"{doc.number}-r{revision}.pdf",
        data=rendered.pdf,
        content_type="application/pdf",
        related=f"document:{doc.pk}",
    )
    sha = hashlib.sha256(rendered.pdf).hexdigest()
    with transaction.atomic():
        changed = DOCUMENTS.transition(
            Document.objects,
            doc.pk,
            "reissue",
            guard=Q(sha256=doc.sha256, revision=doc.revision),
            file=stored,
            sha256=sha,
            pages=rendered.pages,
            revision=revision,
        )
        if changed:
            DOCUMENTS.mirror(
                doc, "reissue", file=stored, sha256=sha, pages=rendered.pages, revision=revision
            )
            from sandcorp_kit.documents import signing

            signing.expire_open(doc.pk)
            emit(
                DOCUMENT_REISSUED,
                payload={
                    "document": doc.pk,
                    "type": doc.type,
                    "number": doc.number,
                    "sha256": sha,
                    "revision": revision,
                },
                aggregate=doc,
                actor=principal,
            )
    if not changed:  # 그 사이 다른 일꾼이 다시 발행했거나 서명·무효가 됐다
        storage.discard_file(stored)
        raise DocumentConflict("그 사이 문서 상태가 바뀌었다", extra={"reason": "state"})
    return doc


# --- 무효 ---


def void(principal: Principal, document_id: str, reason: str) -> Document:
    """문서를 무효로 한다. 번호·PDF 는 남는다. 이미 무효면 그대로."""
    doc = get_document(principal, document_id, scope=SCOPE_VOID)
    reason = reason.strip()
    if not reason or len(reason) > 200:
        raise InvalidArgs("무효 사유가 필요하다", fields={"reason": ["required"]})
    if doc.status == _D.VOID:
        return doc
    at = now()
    with transaction.atomic():
        DOCUMENTS.transition_or_raise(
            Document.objects, doc.pk, "void", void_at=at, void_reason=reason
        )
        DOCUMENTS.mirror(doc, "void", void_at=at, void_reason=reason)
        from sandcorp_kit.documents import signing

        signing.expire_open(doc.pk)
        emit(
            DOCUMENT_VOIDED,
            payload={"document": doc.pk, "type": doc.type, "number": doc.number},
            aggregate=doc,
            actor=principal,
        )
    return doc
