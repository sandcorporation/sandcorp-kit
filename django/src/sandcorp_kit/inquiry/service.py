"""접수(spec/modules/inquiry.md 「접수」) — 모든 접수의 입구는 `submit` 한 곳이다.

순서: ① 바깥 `atomic` 안이면 `KitConfigError` ② IP 시도 셈(자동 커밋 — 넘으면 `RateLimited`)
③ honeypot 이 차 있으면 저장 없이 끝 ④ 검증(본문 길이는 봉인 전 평문으로) → 저장(이름·이메일·전화·
연락처 원문·본문은 봉인) → 감사 `inquiry.submitted`(id 만)·사건 `received`(id 만)를 한 트랜잭션으로.

처리(`answer`·`close`)는 스코프 `inquiry.handle` → 전이표 조건부 UPDATE → 감사·접속기록 `update`·
사건(`answered`·`closed`)을 한 트랜잭션으로 한다.

답장(`reply`)은 처리 표시 + 메일 한 통이다 — 권한 → 완료 기록 확인(결속) → 상태 →
이메일 → 한 savepoint 안에서 `notify.send` + 조건부 UPDATE(0행이면 savepoint 를 롤백해
이번 호출의 메일을 지운다).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from django.apps import apps
from django.db import connection, transaction

from sandcorp_kit.audit.record import record_change
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.encfields import Unreadable
from sandcorp_kit.core.errors import (
    FeatureUnavailable,
    KitConfigError,
    NeedsHuman,
    NotFound,
    Rejected,
)
from sandcorp_kit.core.events import emit
from sandcorp_kit.core.phone import InvalidPhone, parse
from sandcorp_kit.core.principal import Principal
from sandcorp_kit.core.scoped import get_scoped, update_rows
from sandcorp_kit.inquiry import attempts, conf, reply_status
from sandcorp_kit.inquiry.errors import IdempotencyConflict, RateLimited
from sandcorp_kit.inquiry.events import ANSWERED, CLOSED, RECEIVED
from sandcorp_kit.inquiry.models import SCOPE_HANDLE, Inquiry
from sandcorp_kit.inquiry.states import INQUIRIES
from sandcorp_kit.perm.check import require
from sandcorp_kit.privacy import access
from sandcorp_kit.privacy.models import AccessLog

if TYPE_CHECKING:
    from sandcorp_kit.notify.models import Message

AUDIT_SUBMITTED = "inquiry.submitted"
AUDIT_ANSWERED = "inquiry.answered"
AUDIT_CLOSED = "inquiry.closed"
AUDIT_REPLIED = "inquiry.replied"
AUDIT_REPLY_RESENT = "inquiry.reply_resent"
NAME_MAX = 100
EMAIL_MAX = 254
CONTACT_MAX = 200
_EMAIL = re.compile(r"[^@\s]+@[^@\s.]+(?:\.[^@\s.]+)+")


@dataclass(frozen=True, slots=True)
class Submission:
    """바깥에서 받은 접수 입력. `kind` 가 비면 선언한 종류의 첫째."""

    name: str
    body: str
    email: str = ""
    phone: str = ""
    contact: str = ""  # 연락처 원문(자유 글) — 이메일·전화가 없을 때 이것만 와도 접수한다
    kind: str = ""
    honeypot: str = ""  # 사람 눈에 안 보이는 칸 — 차 있으면 봇이다


@dataclass(frozen=True, slots=True)
class Clean:
    name: str
    email: str
    phone: str
    contact: str
    body: str
    kind: str


def _read_contact(contact: str) -> tuple[str, str]:
    """연락처 원문이 통째로 이메일이나 전화로 읽히면 `(이메일, 전화)` 로 — 못 읽으면 둘 다 빈 값.
    글 안에서 주소·번호를 뽑아내지 않는다(통째로 읽힐 때만)."""
    lowered = contact.lower()
    if len(lowered) <= EMAIL_MAX and _EMAIL.fullmatch(lowered):
        return lowered, ""
    try:
        return "", parse(contact).canonical
    except InvalidPhone:
        return "", ""


def validate(submission: Submission) -> Clean:
    """입력 검사 — 틀린 칸을 모두 모아 `Rejected`(`fields`). 값은 보정만 한다(공백·소문자)."""
    problems: dict[str, list[str]] = {}
    name = submission.name.strip()
    if not name:
        problems["name"] = ["required"]
    elif len(name) > NAME_MAX:
        problems["name"] = ["too_long"]

    email = submission.email.strip().lower()
    if email and (len(email) > EMAIL_MAX or not _EMAIL.fullmatch(email)):
        problems["email"] = ["invalid"]
    phone = submission.phone.strip()
    canonical = ""
    if phone:
        try:
            canonical = parse(phone).canonical
        except InvalidPhone:
            problems["phone"] = ["invalid"]
    contact = submission.contact.strip()
    if len(contact) > CONTACT_MAX:
        problems["contact"] = ["too_long"]
    if not email and not phone and not contact:
        problems.setdefault("email", ["required"])
        problems.setdefault("phone", ["required"])
    elif contact and len(contact) <= CONTACT_MAX:
        # 원문은 그대로 두고, 비어 있는 이메일·전화 칸만 읽힌 값으로 채운다(적은 값은 덮지 않는다).
        read_email, read_phone = _read_contact(contact)
        email = email or read_email
        canonical = canonical or read_phone

    body = submission.body.strip()
    if not body:
        problems["body"] = ["required"]
    elif len(body) > conf.body_max():  # 봉인 전 평문 길이
        problems["body"] = ["too_long"]

    kinds = conf.kinds()
    kind = submission.kind.strip() or kinds[0]
    if kind not in kinds:
        problems["kind"] = ["invalid"]

    if problems:
        raise Rejected("문의 입력이 틀렸다", fields=problems)
    return Clean(name=name, email=email, phone=canonical, contact=contact, body=body, kind=kind)


def submit(
    submission: Submission, *, ip: str, principal: Principal | None = None
) -> Inquiry | None:
    """문의 하나를 접수한다. `principal` 이 있으면 `submitter_sub` 를 채운다(없으면 익명).

    `ip` 는 필수(빈 값은 `unknown` 한 칸)이고 같은 IP 가 창(기본 15분) 안에 한도(기본 5회)를 넘으면
    `RateLimited`. honeypot 이 차 있으면 시도엔 세고 아무것도 저장하지 않은 채 None 을 돌려준다
    (호출자는 정상과 같은 응답을 준다)."""
    if (connection.in_atomic_block or not connection.get_autocommit()) and not conf.allow_atomic():
        raise KitConfigError(
            "inquiry.submit 은 바깥 트랜잭션(atomic·자동 커밋 끔) 안에서 못 부른다 — "
            "시도 셈이 바깥 롤백과 "
            "함께 사라져 한도가 무력해진다(ATOMIC_REQUESTS 앱은 뷰를 non_atomic_requests 로 둔다)"
        )
    retry = attempts.hit(ip)  # 자동 커밋 — 아래 접수가 롤백돼도 남는다
    if retry is not None:
        raise RateLimited("접수가 너무 잦다 — 잠시 뒤 다시 시도한다", retry_after=retry)
    if submission.honeypot:
        return None
    clean = validate(submission)
    with transaction.atomic():
        created = Inquiry(
            submitter_sub=principal.sub if principal is not None else "",
            name=clean.name,
            email=clean.email,
            phone=clean.phone,
            contact=clean.contact,
            body=clean.body,
            kind=clean.kind,
            status=Inquiry.Status.OPEN,
            received_at=now(),
        )
        INQUIRIES.check_initial(Inquiry.Status.OPEN, created)
        created.save(force_insert=True)
        _audit(AUDIT_SUBMITTED, created)
        emit(RECEIVED, payload={"id": created.pk}, aggregate=created, actor=principal)
    return created


def answer(principal: Principal, inquiry_id: str) -> Inquiry:
    """직원이 처리했다고 표시한다(`open → answered`) — `answered_at`·`handled_by` 를 한 UPDATE 로.

    스코프 `inquiry.handle`. 메일이 나갔다는 뜻이 아니다. 이미 답했거나 닫힌 문의는 `Conflict`
    (`IllegalTransition`), 없는 문의·다른 테넌트의 문의는 `NotFound`."""
    return _handle(
        principal,
        inquiry_id,
        "answer",
        AUDIT_ANSWERED,
        ANSWERED,
        answered_at=now(),
        handled_by=principal.sub,
    )


def close(principal: Principal, inquiry_id: str) -> Inquiry:
    """더 처리하지 않는다(`open`·`answered → closed`) — `closed_at`. 답 없이도 닫는다(스팸·중복).

    스코프 `inquiry.handle`. 이미 닫힌 문의는 `Conflict`, 없는 문의·다른 테넌트의 문의는
    `NotFound`."""
    return _handle(principal, inquiry_id, "close", AUDIT_CLOSED, CLOSED, closed_at=now())


def _handle(
    principal: Principal,
    inquiry_id: str,
    edge: str,
    audit_action: str,
    event: str,
    **fields: Any,  # Any: 전이가 쓰는 열 값(시각·처리자)
) -> Inquiry:
    """전이 하나 — 조건부 UPDATE 가 한 행을 한 번만 바꾼다. 같은 트랜잭션에 감사·접속기록·사건."""
    require(principal, SCOPE_HANDLE)
    with transaction.atomic():
        changed = INQUIRIES.transition(Inquiry.objects, inquiry_id, edge, **fields)
        try:
            row = get_scoped(Inquiry, inquiry_id)
        except Inquiry.DoesNotExist:
            raise NotFound(f"문의 {inquiry_id} 이(가) 없다") from None
        if not changed:  # 지금 상태에서 쓸 수 없는 간선 — 경합에 진 쪽도 여기다
            raise INQUIRIES.error(
                f"Inquiry: {row.status} 에서 {edge} 할 수 없다",
                extra={"current": row.status, "edge": edge},
            )
        _audit(audit_action, row)
        access.record(
            AccessLog.Action.UPDATE,
            target_type=Inquiry._meta.label,
            target_id=row.pk,
            detail={"edge": edge},
            principal=principal,
        )
        emit(event, payload={"id": row.pk}, aggregate=row, actor=principal)
    return row


def _audit(action: str, inquiry: Inquiry) -> None:
    # 개인정보가 감사에 들어가지 않게 id·종류만 싣는다(값 diff 를 남기지 않는다).
    record_change(
        action,
        target_type="inquiry",
        target_id=inquiry.pk,
        changes={},
        meta={"kind": inquiry.kind},
    )


@dataclass(frozen=True, slots=True)
class Replied:
    """`reply` 의 결과 — 문의와 그 답장 메일(notify `Message`). 같은 키 재호출은 앞 결과."""

    inquiry: Inquiry
    message: Message


class _Lost(Exception):
    """조건부 UPDATE 가 0행 — 다른 호출이 먼저 이겼다(savepoint 를 롤백하는 신호)."""


def reply_key(inquiry_id: str, caller_key: str) -> str:
    """notify 멱등 키 — 호출자 키만이면 다른 문의의 `Message` 를 돌려받으므로 문의 id 를 넣는다."""
    return f"inquiry.reply:{inquiry_id}:{caller_key}"


def reply(principal: Principal, inquiry_id: str, body: str, *, idempotency_key: str) -> Replied:
    """처리 표시 + 메일 답장 한 통(M6 notify). 스코프 `inquiry.handle`.

    ① 권한·테넌트 ② **완료 기록을 상태 검사보다 먼저** 본다 — 이 호출의 notify 키
    (`inquiry.reply:<문의 id>:<호출자 키>`)의 `Message` 가 이미 있고 테넌트·`related`·수신자·`vars`
    가 맞으면 앞 결과를 그대로 돌려준다(응답이 사라진 뒤의 같은 재호출이 이미 `answered` 라는
    이유로 `Conflict` 가 되지 않는다), 어긋나면 `IdempotencyConflict`(메일·전이 0)
    ③ 없을 때만 상태: `open` 은 첫 답장, `answered` 는 실패한 메일의 재전송(새 키), `closed` 는
    `Conflict` ④ 이메일이 없으면 `Rejected`·복호 실패면 `NeedsHuman` ⑤ 한 savepoint 에서
    `notify.send` + 조건부 UPDATE — 0행이면 savepoint 를 롤백(이번 호출의 Message·Outbox 삭제)한 뒤
    이미 성공한 다른 호출의 기록만 다시 읽는다. notify 가 없으면 `FeatureUnavailable`(501).
    """
    require(principal, SCOPE_HANDLE)
    if not apps.is_installed("sandcorp_kit.notify"):
        raise FeatureUnavailable("notify", "notify 모듈이 없어 메일 답장을 보낼 수 없다")
    template = conf.reply_template()
    if not template:
        raise KitConfigError(
            "SANDCORP_KIT['INQUIRY']['REPLY_TEMPLATE'] 이 없다 — reply 는 필요하다"
        )
    problems: dict[str, list[str]] = {}
    if not body.strip():
        problems["body"] = ["required"]
    if not idempotency_key:
        problems["idempotency_key"] = ["required"]
    elif len(idempotency_key) > conf.REPLY_KEY_MAX:
        problems["idempotency_key"] = ["too_long"]
    if problems:
        raise Rejected("답장 입력이 틀렸다", fields=problems)
    with transaction.atomic():
        # 문의 행 잠금이 먼저다 — Message·notify 기록에 닿기 전에 얻어 reply·close 가 한 줄로 서고
        # 잠금 순서(문의 → Message)가 하나다(교착 없음). 잠금 읽기라 RR 에서도 최신 커밋을 본다.
        row = _load(inquiry_id, lock=True)
        key = reply_key(row.pk, idempotency_key)
        email = row.email
        prior = _prior(key, row, email, body)
        if prior is not None:
            return Replied(row, prior)
        resend_of = _resend_target(row)  # 첫 답장이면 None, 재전송이면 옛 Message id
        if isinstance(email, Unreadable):
            raise NeedsHuman("이메일을 복호하지 못해 답장을 보낼 수 없다")
        if not email:
            raise Rejected("답장할 이메일이 없다", fields={"email": ["required"]})
        try:
            with (
                transaction.atomic()
            ):  # savepoint — 0행이면 이번 호출의 Message·Outbox 가 같이 사라진다
                message = _send(template, email, body, row, key)
                if not _bound(message, row, email, body):
                    raise IdempotencyConflict("같은 notify 키가 다른 대상에 쓰였다")
                if not _write(principal, row, message, resend_of):
                    raise _Lost
        except _Lost:
            return _lost(row.pk, key, email, body)
        fresh = _load(row.pk)
        first = resend_of is None
        _audit(AUDIT_REPLIED if first else AUDIT_REPLY_RESENT, fresh)
        access.record(
            AccessLog.Action.UPDATE,
            target_type=Inquiry._meta.label,
            target_id=fresh.pk,
            detail={"edge": "reply", "resend": not first},
            principal=principal,
        )
        if first:  # 처리 표시가 한 번 일어났다 — 재전송은 전이가 아니라 사건이 없다
            emit(ANSWERED, payload={"id": fresh.pk}, aggregate=fresh, actor=principal)
    return Replied(fresh, message)


def _load(inquiry_id: str, *, lock: bool = False) -> Inquiry:
    try:
        if lock:
            return get_scoped(Inquiry, inquiry_id, lock=True)
        return get_scoped(Inquiry, inquiry_id)
    except Inquiry.DoesNotExist:
        raise NotFound(f"문의 {inquiry_id} 이(가) 없다") from None


def _send(template: str, email: str, body: str, row: Inquiry, key: str) -> Message:
    from sandcorp_kit.notify import service as notify_service

    try:
        return notify_service.send(
            template,
            to=email,
            vars={"body": body, "id": row.pk},
            related=row,
            idempotency_key=key,
        )
    except NotFound:
        raise KitConfigError(f"답장 템플릿 {template!r} 이(가) 없다") from None


def _bound(message: Message, row: Inquiry, email: str, body: str) -> bool:
    """notify 키의 `Message` 가 이 문의·수신자·본문의 것인가(테넌트·`related`·수신자·`vars`)."""
    return (
        str(message.tenant_id) == str(row.tenant_id)
        and message.related_type == Inquiry._meta.label_lower
        and message.related_id == row.pk
        and message.recipient == email
        and message.vars.get("id") == row.pk
        and message.vars.get("body") == body
    )


def _prior(key: str, row: Inquiry, email: object, body: str) -> Message | None:
    """이 키로 이미 쓴 Message — 결속이 맞으면 그것, 없으면 None, 어긋나면 `IdempotencyConflict`."""
    from sandcorp_kit.notify.models import Message

    found = Message.objects.filter(idempotency_key=key).first()
    if found is None:
        return None
    if isinstance(email, Unreadable):
        raise NeedsHuman("이메일을 복호하지 못해 앞 답장과 대조할 수 없다")
    if not isinstance(email, str) or not _bound(found, row, email, body):
        raise IdempotencyConflict("같은 notify 키가 다른 문의·수신자·본문에 쓰였다")
    return found


def _resend_target(row: Inquiry) -> int | None:
    """상태로 가른다 — `open` 은 첫 답장(None), `answered` 는 실패 메일의 재전송(옛 Message id)."""
    from sandcorp_kit.notify.models import Message

    if row.status == Inquiry.Status.OPEN:
        return None
    if row.status != Inquiry.Status.ANSWERED:
        raise INQUIRIES.error(
            f"Inquiry: {row.status} 에서 reply 할 수 없다",
            extra={"current": row.status, "edge": "reply"},
        )
    old = (
        None
        if row.reply_message_id is None
        else Message.objects.filter(pk=row.reply_message_id).first()
    )
    if old is None:
        raise INQUIRIES.error(
            "Inquiry: 메일 없이 처리 표시만 된 문의에는 reply 할 수 없다",
            extra={"current": row.status, "edge": "reply"},
        )
    if old.status in (Message.Status.FAILED, Message.Status.CANCELLED):
        return old.pk
    if old.status == Message.Status.UNKNOWN:
        raise NeedsHuman(
            "앞 답장 메일을 보냈는지 알 수 없다 — notify 의 사람 확인으로 가린 뒤 다시"
        )
    raise INQUIRIES.error(  # queued·sending·accepted·delivered — 이미 나갔거나 나가는 중
        f"Inquiry: 앞 답장 메일이 {old.status} 라 다시 보낼 수 없다",
        extra={"current": row.status, "edge": "reply", "reply_status": reply_status.of(old.status)},
    )


def _write(principal: Principal, row: Inquiry, message: Message, resend_of: int | None) -> bool:
    """조건부 UPDATE — 첫 답장은 `answer` 간선(`WHERE status='open'`)에 `reply_message_id` 를 얹고,
    재전송은 `WHERE status='answered' AND reply_message_id=<옛 id>` 로 그 칸만 바꾼다."""
    if resend_of is None:
        return bool(
            INQUIRIES.transition(
                Inquiry.objects,
                row.pk,
                "answer",
                answered_at=now(),
                handled_by=principal.sub,
                reply_message_id=message.pk,
            )
        )
    return bool(
        update_rows(
            Inquiry.objects.filter(
                pk=row.pk, status=Inquiry.Status.ANSWERED, reply_message_id=resend_of
            ),
            reply_message_id=message.pk,
        )
    )


def _lost(inquiry_id: str, key: str, email: str, body: str) -> Replied:
    """경합에 졌다(savepoint 는 이미 롤백) — 문의를 다시 읽어 **이미 성공한 같은 키의 호출**이면 그
    결과를, 아니면 지금 상태로 `Conflict`(패자의 메일은 커밋되지 않는다)."""
    from sandcorp_kit.notify.models import Message

    # 잠금 읽기 — REPEATABLE READ 의 일반 읽기는 옛 스냅숏이라 방금 커밋된 승자가
    # 안 보인다. 잠금 읽기는 늘 커밋된 최신 행을 읽는다.
    current = _load(inquiry_id, lock=True)
    won = (
        None
        if current.reply_message_id is None
        else Message.objects.select_for_update().filter(pk=current.reply_message_id).first()
    )
    if won is not None and won.idempotency_key == key and _bound(won, current, email, body):
        return Replied(current, won)
    raise INQUIRIES.error(
        f"Inquiry: {current.status} 에서 reply 할 수 없다 — 다른 처리가 먼저 끝났다",
        extra={"current": current.status, "edge": "reply"},
    )
