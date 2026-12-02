"""간이 전자서명(spec/modules/documents.md 「전자서명」, design.md M10·D2).

서명 요청은 발행된 문서의 **그 판**(해시·`revision`)에 묶인다. 서명자는 로그인하지 않고 링크(토큰)로
들어오며, 입구(HTTP `sign_http`·주기 작업·관리 명령)는 모두 이 함수들을 부른다 — 코드 시도 제한·
판 일치·동의·감사 사슬이 여기 한 자리에 있다.

흐름: ① `request_signature`(발행자, `documents.sign`) → 링크를 notify 로 보낸다. ② `send_code` →
연락처로 6자리 코드. ③ `verify_code` → 열람 증표(30분). ④ `serve_document` → 서명할 PDF 를 내보낸다
(이 뒤에만 서명). ⑤ `sign` → 서명·`signed`. ⑥ `complete` → 완료본(원본 + 서명 쪽
+ 증적 쪽)·감사 사슬·
교부(`deliver`). ⑥은 실패해도 서명은 남고 주기 작업(`sweep`)이 이어 받는다.

토큰·코드·증표는 해시(HMAC)만 저장하고, notify `Message` 에 남은 링크·코드 본문은 요청이 끝나면
`scrub_messages` 가 비운다. 이 확인은 연락처를 쥔 사람임을 보일 뿐 실명 신원 확인이 아니다.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import io
import logging
import re
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta

from django.apps import apps
from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from sandcorp_kit.core import ids, phone
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.conf import kit_settings
from sandcorp_kit.core.context import current_tenant_or_none, with_tenant
from sandcorp_kit.core.errors import (
    FeatureUnavailable,
    InvalidArgs,
    NotFound,
    NotPermitted,
    Rejected,
)
from sandcorp_kit.core.events import declare_event, emit
from sandcorp_kit.core.models import Tenant
from sandcorp_kit.core.principal import Principal
from sandcorp_kit.core.scoped import get_scoped, scoped_update
from sandcorp_kit.core.transitions import DONE, OPEN, Edge, StateMachine
from sandcorp_kit.documents import render, service
from sandcorp_kit.documents.errors import DocumentConflict, RenderFailed
from sandcorp_kit.documents.models import Document, Signature, SignRequest
from sandcorp_kit.documents.render import FileInput
from sandcorp_kit.documents.templates import BUILTIN, build_sheet
from sandcorp_kit.perm.check import require
from sandcorp_kit.storage import service as storage
from sandcorp_kit.storage.errors import UploadRejected
from sandcorp_kit.storage.models import StoredFile

ops = logging.getLogger("sandcorp_kit.ops")

SIGN_COMPLETED = declare_event("documents.sign.completed")

SCOPE_SIGN = "documents.sign"
SIGNATURE_PURPOSE = "document_signatures"
SECURITY_ACTION = "documents.sign"
AUDIT_TARGET = "documents.signrequest"

CODE_TTL = timedelta(minutes=5)
CODE_FAILURES = 5
RESEND_LIMIT = 3
RESEND_WINDOW = timedelta(hours=1)
ACCESS_TTL = timedelta(minutes=30)
LINK_TTL_DAYS = 7
DOWNLOAD_TTL = timedelta(days=30)
MAX_SIGNATURE_IMAGE = 200 * 1024
MAX_COMPLETE_ATTEMPTS = 5
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"

CONSENT_VERSION = "1"
CONSENT_TEXT = (
    "전자적 방식으로 이 문서에 서명하는 데 동의합니다. 이 서명은 문서를 받은 연락처로 확인한 "
    "코드와 서명 기록(시각·접속 정보·문서 해시)으로 남으며, 실명 신원 확인이 아닙니다."
)
LIMITS_TEXT = (
    "이 증적은 서명 링크를 받은 연락처를 쥔 사람이 코드를 확인하고 서명했음을 보이는 간이 전자서명 "
    "기록이다. 서명자의 실명 신원을 확인한 것이 아니며, 공동인증서 등 인증서 기반 "
    "전자서명이 아니다."
)

_S = SignRequest.Status
_OPEN_STATES = (_S.SENT, _S.VIEWED)

SIGN_REQUESTS = StateMachine(
    SignRequest,
    kinds={
        _S.SENT: OPEN,
        _S.VIEWED: OPEN,
        _S.SIGNED: DONE,
        _S.DECLINED: DONE,
        _S.EXPIRED: DONE,
        _S.LOCKED: DONE,
    },
    initial={_S.SENT},
    edges={
        "view": Edge({_S.SENT}, _S.VIEWED),
        "sign": Edge({_S.VIEWED}, _S.SIGNED),
        "decline": Edge({_S.SENT, _S.VIEWED}, _S.DECLINED),
        "expire": Edge({_S.SENT, _S.VIEWED}, _S.EXPIRED),
        "lock": Edge({_S.SENT, _S.VIEWED}, _S.LOCKED),
    },
)

# --- notify 템플릿 — 앱이 같은 key 로 먼저 만들어 두면 그것을 쓴다 ---

_TEMPLATE_TEXT: dict[str, dict[str, tuple[str, str]]] = {
    "link": {
        "email": (
            "[#{issuer}] #{title} 서명 요청",
            "#{signer} 님,\n\n#{issuer} 에서 #{title}(#{number}) 서명을 요청했습니다.\n"
            "아래 링크에서 확인하고 서명해 주세요. #{expires} 까지 유효합니다.\n#{link}",
        ),
        "phone": (
            "",
            "[#{issuer}] #{title}(#{number}) 서명 요청 #{link} (#{expires} 까지)",
        ),
    },
    "code": {
        "email": (
            "[#{issuer}] 서명 확인 코드",
            "서명 확인 코드는 #{code} 입니다. #{minutes}분 안에 입력해 주세요. "
            "요청하지 않았다면 이 메일을 무시해 주세요.",
        ),
        "phone": ("", "[#{issuer}] 서명 확인 코드 #{code} (#{minutes}분 안에 입력)"),
    },
    "done": {
        "email": (
            "[#{issuer}] #{title} 서명 완료본",
            "#{signer} 님,\n\n#{title}(#{number}) 서명이 끝났습니다. 완료본은 #{expires} 까지 "
            "아래 링크에서 내려받을 수 있습니다.\n#{link}",
        ),
        "phone": ("", "[#{issuer}] #{title}(#{number}) 서명 완료본 #{link} (#{expires} 까지)"),
    },
}


def template_key(kind: str, contact_kind: str) -> str:
    return f"documents.sign.{kind}.{contact_kind}"


def install_templates() -> None:
    """지금 테넌트에 서명 알림 템플릿 여섯 개를 깐다(있으면 그대로 — 앱이 문구를 바꿀 수 있다)."""
    from sandcorp_kit.notify.models import ChannelKind, Template

    for kind, by_channel in _TEMPLATE_TEXT.items():
        for contact_kind, (subject, body) in by_channel.items():
            key = template_key(kind, contact_kind)
            if not Template.objects.filter(key=key).exists():
                channel = ChannelKind.EMAIL if contact_kind == "email" else ChannelKind.SMS
                Template(key=key, channel=channel, subject=subject, body=body).save()


# --- 작은 도우미 ---


def _conf() -> Mapping[str, object]:
    value = kit_settings().get("DOCUMENTS", {})
    return value if isinstance(value, Mapping) else {}


def consent() -> tuple[str, str]:
    """동의 문구와 그 판 — 앱이 `DOCUMENTS.SIGN_CONSENT_TEXT`·`SIGN_CONSENT_VERSION` 으로 바꾼다."""
    conf = _conf()
    return (
        str(conf.get("SIGN_CONSENT_TEXT") or CONSENT_TEXT),
        str(conf.get("SIGN_CONSENT_VERSION") or CONSENT_VERSION),
    )


def hash_secret(purpose: str, value: str) -> str:
    """토큰·코드·증표의 저장값 — HMAC-SHA256(서버 비밀). 목적마다 키가 달라 서로 못 쓴다."""
    key = hashlib.sha256(
        f"sandcorp-kit:documents:{purpose}:".encode() + settings.SECRET_KEY.encode()
    )
    return hmac.new(key.digest(), value.encode(), hashlib.sha256).hexdigest()


def _same(stored: str, purpose: str, value: str) -> bool:
    return bool(stored) and hmac.compare_digest(stored, hash_secret(purpose, value))


def _who(principal: Principal) -> str:
    return principal.user_id or principal.sub


def _link(token: str) -> str:
    base = str(_conf().get("SIGN_BASE_URL", "")).rstrip("/")
    return f"{base}/sign/{token}/page"


def _download_link(token: str) -> str:
    base = str(_conf().get("SIGN_BASE_URL", "")).rstrip("/")
    return f"{base}/completed/{token}"


def _stamp(at: datetime) -> str:
    return timezone.localtime(at).strftime("%Y-%m-%d %H:%M:%S")


def _require_ready() -> None:
    if not apps.is_installed("sandcorp_kit.notify"):
        raise FeatureUnavailable("서명 링크를 보내려면 notify 가 필요하다")
    from sandcorp_kit.audit import chain

    if not chain.enabled():
        raise FeatureUnavailable("전자서명은 감사 해시 사슬(AUDIT.HASH_CHAIN)이 켜져 있어야 한다")


def normalize_contact(value: str) -> tuple[str, str]:
    """연락처 → (종류, 정규형). 휴대전화는 canonical, 메일은 소문자. 틀리면 `InvalidArgs`."""
    text = value.strip()
    if "@" in text:
        try:
            validate_email(text)
        except ValidationError:
            raise InvalidArgs("연락처가 틀렸다", fields={"signer_contact": ["invalid"]}) from None
        return "email", text.lower()
    try:
        return "phone", phone.read(text).canonical
    except Rejected:
        raise InvalidArgs("연락처가 틀렸다", fields={"signer_contact": ["invalid"]}) from None


def mask_contact(kind: str, contact: str) -> str:
    if kind == "phone":
        return phone.mask(contact)
    name, _, host = contact.partition("@")
    return f"{name[:2]}***@{host}"


def _audit(action: str, req: SignRequest, **hashes: object) -> None:
    """감사 사슬에 한 줄(업무와 같은 트랜잭션). 이름·연락처·코드는 넣지 않는다(해시·시각·방식만)."""
    from sandcorp_kit.audit.record import record_change

    record_change(
        action,
        target_type=AUDIT_TARGET,
        target_id=req.pk,
        changes={k: (None, v) for k, v in hashes.items()},  # type: ignore[misc]  # JSON 값
        meta={"document": req.document_id, "contact_kind": req.contact_kind},
    )


def _security(reason: str, *, tenant_id: str | None, request: str = "") -> None:
    if not apps.is_installed("sandcorp_kit.audit"):
        return
    from sandcorp_kit.audit.security import record_security

    record_security(
        SECURITY_ACTION,
        reason,
        meta={"request": request} if request else None,
        tenant_id=tenant_id,
    )


# --- 발행자 쪽 ---


def get_request(
    principal: Principal, request_id: str, *, scope: str = "documents.read"
) -> SignRequest:
    found = SignRequest.objects.filter(pk=request_id).first()
    if found is None:
        raise NotFound("서명 요청이 없다")
    require(principal, scope, found)
    return found


def list_requests(principal: Principal, document_id: str) -> list[SignRequest]:
    service.get_document(principal, document_id)
    return list(SignRequest.objects.filter(document_id=document_id).order_by("-created_at", "-pk"))


def expire_open(document_id: str) -> int:
    """문서의 열려 있는 서명 요청을 모두 `expired` 로 — 다시 발행·무효·서명 완료·요청 교체가 부른다.
    기한·낡음 만료처럼 요청마다 감사 변경 기록을 남기고 알림 본문을 비운다(`_close`)."""
    count = 0
    for req in list(SignRequest.objects.filter(document_id=document_id, status__in=_OPEN_STATES)):
        count += _close(req, "expire")
    return count


def request_signature(
    principal: Principal,
    document_id: str,
    *,
    signer_name: str,
    signer_contact: str,
    ttl_days: int | None = None,
) -> SignRequest:
    """발행된 문서의 지금 판에 서명을 요청한다. 같은 문서의 열린 요청은 무효가 되고(한 번에 하나),
    링크는 notify 로 서명자에게만 간다 — 돌려주는 값에는 토큰이 없다."""
    require(principal, SCOPE_SIGN)
    _require_ready()
    name = signer_name.strip()
    if not name or len(name) > 100:
        raise InvalidArgs("서명자 이름이 필요하다", fields={"signer_name": ["required"]})
    kind, contact = normalize_contact(signer_contact)
    days = LINK_TTL_DAYS if ttl_days is None else ttl_days
    if not 1 <= days <= 30:
        raise InvalidArgs("유효 기간은 1~30일", fields={"ttl_days": ["out_of_range"]})
    tenant = current_tenant_required()
    doc = service.get_document(principal, document_id, scope=SCOPE_SIGN)
    secret = ids.token_urlsafe(32)
    at = now()
    with transaction.atomic():
        fresh = Document.objects.select_for_update().filter(pk=doc.pk).first()
        if (
            fresh is None
            or fresh.status != Document.Status.ISSUED
            or not fresh.sha256
            or fresh.file_id is None
        ):
            raise DocumentConflict("서명을 받을 수 있는 문서가 아니다", extra={"reason": "state"})
        expire_open(fresh.pk)
        req = SignRequest(
            document=fresh,
            document_sha256=fresh.sha256,
            document_revision=fresh.revision,
            signer_name=name,
            signer_contact=contact,
            contact_kind=kind,
            token_hash="",
            expires_at=at + timedelta(days=days),
            created_by=_who(principal),
            created_at=at,
        )
        token = f"{tenant.pk}.{req.pk}.{secret}"
        req.token_hash = hash_secret("link", token)
        SIGN_REQUESTS.check_initial(_S.SENT, req)
        req.save(force_insert=True)
        install_templates()
        _send(
            "link",
            req,
            tenant,
            fresh,
            key=f"documents.sign.link:{req.pk}",
            link=_link(token),
            expires=_stamp(req.expires_at),
        )
        _audit("documents.sign.requested", req, document_sha256=req.document_sha256)
    return req


def _tenant_of(req: SignRequest) -> Tenant:
    return Tenant.objects.get(pk=req.tenant_id)  # check_tenancy: allow — 테넌트 행


def current_tenant_required() -> Tenant:
    tenant = current_tenant_or_none()
    if tenant is None:
        from sandcorp_kit.core.context import current_tenant

        return current_tenant()
    return tenant


def _send(
    kind: str, req: SignRequest, tenant: Tenant, doc: Document, *, key: str, **values: object
) -> str:
    from sandcorp_kit.notify import service as notify

    template = service_template_title(doc)
    message = notify.send(
        template_key(kind, req.contact_kind),
        to=req.signer_contact,
        vars={
            "issuer": tenant.name,
            "signer": req.signer_name,
            "title": template,
            "number": doc.number,
            **values,
        },
        related=req,
        idempotency_key=key,
    )
    return str(message.pk)


def service_template_title(doc: Document) -> str:
    from sandcorp_kit.documents.templates import find

    return find(doc.type, doc.template_version).title or doc.type


# --- 서명자 쪽(로그인 없음) ---


@dataclass(frozen=True, slots=True)
class LinkInfo:
    request: str
    status: str
    number: str
    type: str
    pages: int
    contact_hint: str
    contact_kind: str
    expires_at: datetime
    consent_text: str
    consent_version: str
    code_verified: bool


@dataclass(frozen=True, slots=True)
class CodeSent:
    expires_at: datetime
    remaining: int


@dataclass(frozen=True, slots=True)
class Access:
    token: str
    expires_at: datetime


@dataclass(frozen=True, slots=True)
class Signed:
    request: str
    signed_at: datetime
    completed: bool


def _parse(token: str) -> tuple[str, str] | None:
    parts = token.split(".")
    if len(parts) != 3 or any(not p for p in parts) or len(token) > 200:
        return None
    if not (
        len(parts[0]) == 26 and len(parts[1]) == 26 and re.fullmatch(r"[A-Za-z0-9_-]+", parts[2])
    ):
        return None
    return parts[0], parts[1]


@contextmanager
def entered(token: str, purpose: str = "link") -> Iterator[SignRequest]:
    """토큰이 가리키는 테넌트 문맥을 열고 그 서명 요청을 준다. 모양이 틀리거나 없거나 해시가 다르면
    모두 같은 `NotFound`(보안 기록 `documents.sign`). 이미 다른 테넌트로 풀렸으면 거부한다."""
    parsed = _parse(token)
    tenant = None if parsed is None else Tenant.objects.filter(pk=parsed[0]).first()
    if parsed is None or tenant is None:
        _security("token_invalid", tenant_id=None)
        raise NotFound("서명 링크가 없다")
    outer = current_tenant_or_none()
    if outer is not None and outer.pk != tenant.pk:  # 다른 학원 주소로 들어온 링크
        _security("tenant_mismatch", tenant_id=tenant.pk)
        raise NotFound("서명 링크가 없다")
    with with_tenant(tenant):
        req = SignRequest.objects.filter(pk=parsed[1]).first()
        if req is None:
            _security("token_invalid", tenant_id=tenant.pk)
            raise NotFound("서명 링크가 없다")
        stored = req.token_hash if purpose == "link" else req.download_hash
        if not _same(stored, purpose, token):
            _security("token_invalid", tenant_id=tenant.pk, request=req.pk)
            raise NotFound("서명 링크가 없다")
        yield req


def _close(req: SignRequest, edge: str) -> bool:
    """요청을 끝 상태로(조건부) — 옮겼으면 감사 한 줄·알림 본문 비우기까지 하고 True."""
    at = now()
    if not SIGN_REQUESTS.transition(SignRequest.objects, req.pk, edge, decided_at=at):
        return False
    SIGN_REQUESTS.mirror(req, edge, decided_at=at)
    _audit(f"documents.sign.{edge}", req)
    scrub_messages(req.pk)
    return True


def _live(req: SignRequest) -> Document:
    """요청이 아직 쓸 수 있는지 — 열려 있고 만료 전이며 문서의 판이 그대로. 아니면 닫고 거부."""
    if req.status not in _OPEN_STATES:
        raise DocumentConflict(
            "이미 끝난 서명 요청이다", extra={"reason": "closed", "status": req.status}
        )
    if req.expires_at <= now():
        _close(req, "expire")
        raise DocumentConflict("서명 링크가 만료됐다", extra={"reason": "expired"})
    doc = Document.objects.filter(pk=req.document_id).first()
    if (
        doc is None
        or doc.status != Document.Status.ISSUED
        or doc.sha256 != req.document_sha256
        or doc.revision != req.document_revision
    ):
        _close(req, "expire")
        _security("stale", tenant_id=req.tenant_id, request=req.pk)
        raise DocumentConflict("문서가 다시 발행됐거나 무효가 됐다", extra={"reason": "stale"})
    return doc


def link_info(token: str) -> LinkInfo:
    with entered(token) as req:
        doc = _live(req)
        text, version = consent()
        return LinkInfo(
            request=req.pk,
            status=req.status,
            number=doc.number,
            type=doc.type,
            pages=doc.pages,
            contact_hint=mask_contact(req.contact_kind, req.signer_contact),
            contact_kind=req.contact_kind,
            expires_at=req.expires_at,
            consent_text=text,
            consent_version=version,
            code_verified=req.code_verified_at is not None,
        )


def _new_code() -> str:
    return f"{int.from_bytes(ids.token_bytes(4), 'big') % 1_000_000:06d}"


def send_code(token: str) -> CodeSent:
    """연락처로 6자리 코드를 보낸다(해시만 저장, 5분). 시간당 3회까지."""
    with entered(token) as req:
        doc = _live(req)
        at = now()
        started = req.code_window_start
        window_start, sends = (
            (at, 0)
            if started is None or at - started >= RESEND_WINDOW
            else (started, req.code_sends)
        )
        if sends >= RESEND_LIMIT:
            _security("code_rate_limited", tenant_id=req.tenant_id, request=req.pk)
            raise DocumentConflict("코드 재발송 한도를 넘었다", extra={"reason": "rate_limited"})
        code = _new_code()
        expires = at + CODE_TTL
        with transaction.atomic():
            changed = scoped_update(
                SignRequest.objects.filter(
                    pk=req.pk, status__in=_OPEN_STATES, code_sends=req.code_sends
                ).filter(Q(code_window_start=started) if started else Q(code_window_start=None)),
                code_hash=hash_secret("code", f"{req.pk}:{code}"),
                code_expires_at=expires,
                code_sends=sends + 1,
                code_window_start=window_start,
            )
            if not changed:  # 같은 요청의 다른 발송과 겹쳤다
                raise DocumentConflict("코드 발송이 겹쳤다", extra={"reason": "rate_limited"})
            tenant = current_tenant_required()
            _send(
                "code",
                req,
                tenant,
                doc,
                key=f"documents.sign.code:{req.pk}:{req.code_sends + 1}:{window_start.timestamp()}",
                code=code,
                minutes=int(CODE_TTL.total_seconds() // 60),
            )
            _audit("documents.sign.code_sent", req, sends=sends + 1)
        return CodeSent(expires, RESEND_LIMIT - sends - 1)


def verify_code(token: str, code: str) -> Access:
    """받은 코드를 확인한다. 틀림이 5번 쌓이면 요청이 `locked`(다시 발송해도 안 풀린다)."""
    with entered(token) as req:
        _live(req)
        if not re.fullmatch(r"[0-9]{6}", code or ""):
            raise InvalidArgs("코드는 6자리 숫자", fields={"code": ["invalid"]})
        at = now()
        outcome = ""
        access = ids.token_urlsafe(32)
        with transaction.atomic():
            row = SignRequest.objects.select_for_update().filter(pk=req.pk).first()
            if row is None or row.status not in _OPEN_STATES:
                raise DocumentConflict("이미 끝난 서명 요청이다", extra={"reason": "closed"})
            if not row.code_hash or row.code_expires_at is None or row.code_expires_at <= at:
                outcome = "no_code"
            elif _same(row.code_hash, "code", f"{row.pk}:{code}"):
                scoped_update(
                    SignRequest.objects.filter(pk=row.pk),
                    code_hash="",
                    code_expires_at=None,
                    code_verified_at=at,
                    access_hash=hash_secret("access", f"{row.pk}:{access}"),
                    access_expires_at=at + ACCESS_TTL,
                )
                _audit("documents.sign.code_verified", row, verified_at=_stamp(at))
                outcome = "ok"
            else:
                failures = row.code_failures + 1
                scoped_update(SignRequest.objects.filter(pk=row.pk), code_failures=failures)
                outcome = "locked" if failures >= CODE_FAILURES else "wrong"
                if outcome == "locked":
                    SIGN_REQUESTS.transition(SignRequest.objects, row.pk, "lock", decided_at=at)
                    _audit("documents.sign.lock", row, failures=failures)
        if outcome == "ok":
            scrub_messages(req.pk)
            return Access(access, at + ACCESS_TTL)
        if outcome == "no_code":
            raise DocumentConflict("받은 코드가 없거나 만료됐다", extra={"reason": "no_code"})
        _security(
            "code_wrong" if outcome == "wrong" else "locked",
            tenant_id=req.tenant_id,
            request=req.pk,
        )
        if outcome == "locked":
            scrub_messages(req.pk)
            raise DocumentConflict("코드를 너무 많이 틀렸다", extra={"reason": "locked"})
        raise InvalidArgs("코드가 틀렸다", fields={"code": ["invalid"]})


def _need_access(req: SignRequest, access: str) -> None:
    ok = (
        req.code_verified_at is not None
        and req.access_expires_at is not None
        and req.access_expires_at > now()
        and _same(req.access_hash, "access", f"{req.pk}:{access}")
    )
    if not ok:
        _security("access_invalid", tenant_id=req.tenant_id, request=req.pk)
        raise NotPermitted("연락처 확인이 필요하다", extra={"reason": "code_required"})


def serve_document(token: str, access: str) -> bytes:
    """서명할 문서(요청에 묶인 해시의 PDF)를 내보낸다. 저장된 바이트의 해시가 다르면 거부한다."""
    with entered(token) as req:
        doc = _live(req)
        _need_access(req, access)
        if doc.file_id is None:
            raise DocumentConflict("문서 파일이 없다", extra={"reason": "state"})
        data = storage.read_bytes(get_scoped(StoredFile, doc.file_id))
        if hashlib.sha256(data).hexdigest() != req.document_sha256:
            _security("tampered", tenant_id=req.tenant_id, request=req.pk)
            raise DocumentConflict(
                "원본 PDF 가 요청에 묶인 해시와 다르다", extra={"reason": "tampered"}
            )
        at = now()
        with transaction.atomic():
            first = scoped_update(
                SignRequest.objects.filter(pk=req.pk, served_at=None), served_at=at
            )
            if first:
                SIGN_REQUESTS.transition(SignRequest.objects, req.pk, "view", viewed_at=at)
                _audit("documents.sign.viewed", req, document_sha256=req.document_sha256)
        return data


def decline(token: str, access: str) -> None:
    with entered(token) as req:
        _live(req)
        _need_access(req, access)
        _close(req, "decline")


def _signature_image(data: str) -> bytes:
    try:
        raw = base64.b64decode(data, validate=True)
    except (binascii.Error, ValueError):
        raise InvalidArgs("서명 그림이 틀렸다", fields={"image": ["invalid"]}) from None
    if not raw.startswith(PNG_MAGIC) or len(raw) > MAX_SIGNATURE_IMAGE:
        raise InvalidArgs("서명 그림이 틀렸다", fields={"image": ["invalid"]})
    return raw


def sign(
    token: str,
    access: str,
    *,
    method: str,
    consent_accepted: object,
    consent_version: str,
    image: str = "",
    typed_name: str = "",
    ip: str = "",
    user_agent: str = "",
) -> Signed:
    """서명한다 — 동의·코드 확인·문서 열람이 모두 앞서야 한다. 서명하면 요청이 `signed`, 문서가
    `signed`(그 판일 때만), 같은 문서의 다른 열린 요청은 `expired`. 완료본은 이어서 만들고 실패하면
    주기 작업이 이어 받는다."""
    with entered(token) as req:
        doc = _live(req)
        _need_access(req, access)
        text, version = consent()
        if consent_accepted is not True:
            raise InvalidArgs("서명 방식 동의가 필요하다", fields={"consent": ["required"]})
        if consent_version != version:
            raise InvalidArgs("동의 문구 판이 다르다", fields={"consent_version": ["stale"]})
        if req.served_at is None or req.status != _S.VIEWED:
            raise DocumentConflict("서명할 문서를 아직 보지 않았다", extra={"reason": "not_viewed"})
        if method == Signature.Method.DRAW:
            raw = _signature_image(image)
            name = ""
        elif method == Signature.Method.TYPED:
            raw = b""
            name = typed_name.strip()
            if not name or len(name) > 100 or any(ord(c) < 32 for c in name):
                raise InvalidArgs("서명 이름이 필요하다", fields={"typed_name": ["required"]})
        else:
            raise InvalidArgs("서명 방식이 틀렸다", fields={"method": ["invalid"]})
        stored = (
            storage.put_bytes(
                None,
                SIGNATURE_PURPOSE,
                name="signature.png",
                data=raw,
                content_type="image/png",
                related=f"sign:{req.pk}",
            )
            if raw
            else None
        )
        at = now()
        try:
            with transaction.atomic():
                if not SIGN_REQUESTS.transition(SignRequest.objects, req.pk, "sign", decided_at=at):
                    raise DocumentConflict(
                        "그 사이 서명 요청이 바뀌었다", extra={"reason": "closed"}
                    )
                if not service.DOCUMENTS.transition(
                    Document.objects,
                    doc.pk,
                    "sign",
                    guard=Q(sha256=req.document_sha256, revision=req.document_revision),
                ):
                    raise DocumentConflict("문서가 다시 발행됐다", extra={"reason": "stale"})
                expire_open(doc.pk)
                Signature(
                    request=req,
                    method=method,
                    image=stored,
                    typed_name=name,
                    ip=ip[:45],
                    user_agent=user_agent[:255],
                    signed_at=at,
                    consent_text=text,
                    consent_version=version,
                    document_sha256=req.document_sha256,
                    contact_verified_at=req.code_verified_at or at,
                ).save(force_insert=True)
                _audit(
                    "documents.sign.signed",
                    req,
                    document_sha256=req.document_sha256,
                    method=method,
                    consent_version=version,
                    signed_at=_stamp(at),
                )
        except BaseException:
            if stored is not None:
                storage.discard_file(stored)
            raise
    done = False
    with with_tenant(_tenant_of(req)):  # 서명자 입구는 문맥 밖에서 들어온다
        scrub_messages(req.pk)
        try:
            done = complete(req.pk)
        except (RenderFailed, DocumentConflict, NotFound, FeatureUnavailable, UploadRejected):
            ops.warning("documents.sign.complete_failed", extra={"request": req.pk})
    return Signed(req.pk, at, done)


# --- 완료본·교부 ---


def _sheet_context(req: SignRequest, sig: Signature, doc: Document) -> dict[str, object]:
    events: list[tuple[str, str]] = [
        ("서명 요청", _stamp(req.created_at)),
        ("연락처 코드 확인", _stamp(sig.contact_verified_at)),
        ("문서 열람", _stamp(req.served_at or sig.signed_at)),
        ("서명 방식 동의", f"{_stamp(sig.signed_at)} (문구 판 {sig.consent_version})"),
        ("서명", _stamp(sig.signed_at)),
    ]
    kind = "휴대전화" if req.contact_kind == "phone" else "메일"
    return {
        "doc": {
            "number": doc.number,
            "title": service_template_title(doc),
            "sha256": req.document_sha256,
        },
        "signer": {"name": req.signer_name},
        "sig": {
            "method": "직접 그림" if sig.method == Signature.Method.DRAW else "이름 입력",
            "image": sig.image_id or "",
            "typed_name": sig.typed_name,
            "signed_at": _stamp(sig.signed_at),
            "consent_text": sig.consent_text,
        },
        "contact": {"kind": kind, "hint": mask_contact(req.contact_kind, req.signer_contact)},
        "ip": sig.ip,
        "events": events,
        "limits": LIMITS_TEXT,
    }


def _merge(original: bytes, extra: bytes) -> tuple[bytes, int]:
    """원본 PDF 뒤에 서명·증적 쪽을 붙인다(pypdf)."""
    try:
        from pypdf import PdfReader, PdfWriter
        from pypdf.errors import PyPdfError
    except ImportError:
        raise FeatureUnavailable("완료본을 합치려면 pypdf 가 필요하다([documents])") from None
    try:
        writer = PdfWriter()
        for source in (original, extra):
            for page in PdfReader(io.BytesIO(source)).pages:
                writer.add_page(page)
        out = io.BytesIO()
        writer.write(out)
        return out.getvalue(), len(writer.pages)
    except (PyPdfError, ValueError, OSError):
        raise RenderFailed("output") from None


def complete(request_id: str) -> bool:
    """서명을 마친 요청의 완료본(원본 + 서명 쪽 + 증적 쪽)을 만들어 두고 교부한다. 이미 만들었으면
    False. 지금 테넌트 문맥에서 부른다(서비스 일 — 권한은 서명 때 끝났다)."""
    req = SignRequest.objects.filter(pk=request_id, status=_S.SIGNED).first()
    if req is None or req.completed_file_id is not None:
        return False
    try:
        return _complete(req)
    except (RenderFailed, DocumentConflict, UploadRejected):
        scoped_update(
            SignRequest.objects.filter(pk=req.pk), complete_attempts=req.complete_attempts + 1
        )
        raise


def _complete(req: SignRequest) -> bool:
    doc = get_scoped(Document, req.document_id)
    sig = Signature.objects.get(request_id=req.pk)
    if doc.file_id is None:
        raise DocumentConflict("문서 파일이 없다", extra={"reason": "state"})
    original = storage.read_bytes(get_scoped(StoredFile, doc.file_id))
    if hashlib.sha256(original).hexdigest() != req.document_sha256:
        _security("tampered", tenant_id=req.tenant_id, request=req.pk)
        raise DocumentConflict(
            "원본 PDF 가 요청에 묶인 해시와 다르다", extra={"reason": "tampered"}
        )
    files: dict[str, FileInput] = {}
    if sig.image_id:
        image = get_scoped(StoredFile, sig.image_id)
        files[sig.image_id] = FileInput(image.content_type, storage.read_bytes(image))
    source = (BUILTIN / "sign_pages.html").read_text(encoding="utf-8")
    html = build_sheet(source, _sheet_context(req, sig, doc), title="전자서명 증적")
    pages = render.render(html, files)
    merged, total = _merge(original, pages.pdf)
    stored = storage.put_bytes(
        None,
        service.PURPOSE,
        name=f"{doc.number}-signed.pdf",
        data=merged,
        content_type="application/pdf",
        related=f"sign:{req.pk}",
    )
    sha = hashlib.sha256(merged).hexdigest()
    at = now()
    with transaction.atomic():
        changed = scoped_update(
            SignRequest.objects.filter(pk=req.pk, status=_S.SIGNED, completed_file=None),
            completed_file=stored,
            completed_sha256=sha,
            completed_at=at,
        )
        if changed:
            _audit(
                "documents.sign.completed",
                req,
                document_sha256=req.document_sha256,
                completed_sha256=sha,
                pages=total,
                completed_at=_stamp(at),
            )
            emit(
                SIGN_COMPLETED,
                payload={
                    "request": req.pk,
                    "document": doc.pk,
                    "number": doc.number,
                    "document_sha256": req.document_sha256,
                    "completed_sha256": sha,
                },
                aggregate=req,
            )
    if not changed:
        storage.discard_file(stored)
        return False
    deliver(req.pk)
    return True


def deliver(request_id: str) -> bool:
    """완료본 내려받기 링크(30일)를 서명자에게 notify 로 보낸다 — 한 요청에 한 번(교부 기록)."""
    req = SignRequest.objects.filter(pk=request_id, status=_S.SIGNED).first()
    if req is None or req.completed_file_id is None or req.delivery_message_id:
        return False
    doc = get_scoped(Document, req.document_id)
    tenant = _tenant_of(req)
    at = now()
    secret = ids.token_urlsafe(32)
    token = f"{tenant.pk}.{req.pk}.{secret}"
    with transaction.atomic():
        install_templates()
        expires = at + DOWNLOAD_TTL
        message = _send(
            "done",
            req,
            tenant,
            doc,
            key=f"documents.sign.done:{req.pk}",
            link=_download_link(token),
            expires=_stamp(expires),
        )
        changed = scoped_update(
            SignRequest.objects.filter(pk=req.pk, delivery_message_id=""),
            download_hash=hash_secret("download", token),
            download_expires_at=expires,
            delivery_message_id=message,
            delivered_at=at,
        )
        if changed:
            _audit("documents.sign.delivered", req, message=message)
    return bool(changed)


def completed_bytes(token: str) -> tuple[bytes, str]:
    """교부 링크(완료본)로 받는 PDF. 30일 안에서 여러 번 받을 수 있고 받을 때마다 센다."""
    with entered(token, "download") as req:
        if (
            req.status != _S.SIGNED
            or req.completed_file_id is None
            or req.download_expires_at is None
            or req.download_expires_at <= now()
        ):
            _security("download_invalid", tenant_id=req.tenant_id, request=req.pk)
            raise NotFound("서명 링크가 없다")
        stored = get_scoped(StoredFile, req.completed_file_id)
        data = storage.read_bytes(stored)
        if hashlib.sha256(data).hexdigest() != req.completed_sha256:
            _security("tampered", tenant_id=req.tenant_id, request=req.pk)
            raise DocumentConflict("완료본이 기록된 해시와 다르다", extra={"reason": "tampered"})
        scoped_update(SignRequest.objects.filter(pk=req.pk), downloads=req.downloads + 1)
        return data, stored.name


def completed_url(principal: Principal, request_id: str) -> str:
    """발행자가 내려받는 완료본 서명 주소(`documents.read`, 5분)."""
    req = get_request(principal, request_id)
    if req.completed_file_id is None:
        raise DocumentConflict("완료본이 아직 없다", extra={"reason": "state"})
    return storage.download_url(principal, req.completed_file_id)


# --- 쓸어 담기 ---


def scrub_messages(request_id: str) -> int:
    """링크·코드가 들어 있던 알림 본문을 비운다 — 요청이 끝났거나(`signed`·`declined`·`expired`·
    `locked`) 코드를 확인한 뒤. 아직 안 보낸(`queued`·`sending`) 것은 두었다가 다음에 비운다."""
    if not apps.is_installed("sandcorp_kit.notify"):
        return 0
    from sandcorp_kit.notify.models import Message

    req = SignRequest.objects.filter(pk=request_id).first()
    if req is None:
        return 0
    code_done = req.code_verified_at is not None or req.status not in _OPEN_STATES
    link_done = req.status not in _OPEN_STATES
    total = 0
    for kind, done in (("code", code_done), ("link", link_done)):
        if not done:
            continue
        keys = [template_key(kind, c) for c in ("email", "phone")]
        total += scoped_update(
            Message.objects.filter(
                related_type=SignRequest._meta.label_lower,
                related_id=req.pk,
                template__key__in=keys,
            )
            .filter(
                status__in=[
                    Message.Status.ACCEPTED,
                    Message.Status.DELIVERED,
                    Message.Status.FAILED,
                    Message.Status.CANCELLED,
                ]
            )
            .exclude(body=""),
            body="",
            subject="",
            vars={},
        )
    return total


@dataclass(frozen=True, slots=True)
class SweepReport:
    expired: int
    completed: int
    delivered: int
    scrubbed: int
    stuck: int


def sweep(limit: int = 50) -> SweepReport:
    """문맥 테넌트의 서명 뒷정리 — 만료 처리·완료본 이어 만들기·교부·알림 본문 비우기."""
    at = now()
    expired = 0
    for req in list(
        SignRequest.objects.filter(status__in=_OPEN_STATES, expires_at__lte=at)[:limit]
    ):
        _close(req, "expire")
        expired += 1
    completed = delivered = 0
    pending = SignRequest.objects.filter(status=_S.SIGNED, completed_file=None)
    stuck = pending.filter(complete_attempts__gte=MAX_COMPLETE_ATTEMPTS).count()
    for req in list(pending.filter(complete_attempts__lt=MAX_COMPLETE_ATTEMPTS)[:limit]):
        try:
            completed += complete(req.pk)
        except (RenderFailed, DocumentConflict, UploadRejected, NotFound, FeatureUnavailable):
            continue
    for req in list(
        SignRequest.objects.filter(status=_S.SIGNED, delivery_message_id="").exclude(
            completed_file=None
        )[:limit]
    ):
        delivered += deliver(req.pk)
    scrubbed = 0
    closed = SignRequest.objects.exclude(status__in=_OPEN_STATES).order_by("-created_at")[:limit]
    for pk in list(closed.values_list("pk", flat=True)):
        scrubbed += scrub_messages(pk)
    return SweepReport(expired, completed, delivered, scrubbed, stuck)
