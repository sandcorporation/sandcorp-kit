"""접수(spec/modules/inquiry.md 「접수」) — 모든 접수의 입구는 `submit` 한 곳이다.

순서: ① 바깥 `atomic` 안이면 `KitConfigError` ② IP 시도 셈(자동 커밋 — 넘으면 `RateLimited`)
③ honeypot 이 차 있으면 저장 없이 끝 ④ 검증(본문 길이는 봉인 전 평문으로) → 저장(이름·이메일·전화·
본문은 봉인) → 감사 `inquiry.submitted`(id 만)·사건 `received`(id 만)를 한 트랜잭션으로.

처리(`answer`·`close`)는 스코프 `inquiry.handle` → 전이표 조건부 UPDATE → 감사·접속기록 `update`·
사건(`answered`·`closed`)을 한 트랜잭션으로 한다.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from django.db import connection, transaction

from sandcorp_kit.audit.record import record_change
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.errors import KitConfigError, NotFound, Rejected
from sandcorp_kit.core.events import emit
from sandcorp_kit.core.phone import InvalidPhone, parse
from sandcorp_kit.core.principal import Principal
from sandcorp_kit.core.scoped import get_scoped
from sandcorp_kit.inquiry import attempts, conf
from sandcorp_kit.inquiry.errors import RateLimited
from sandcorp_kit.inquiry.events import ANSWERED, CLOSED, RECEIVED
from sandcorp_kit.inquiry.models import SCOPE_HANDLE, Inquiry
from sandcorp_kit.inquiry.states import INQUIRIES
from sandcorp_kit.perm.check import require
from sandcorp_kit.privacy import access
from sandcorp_kit.privacy.models import AccessLog

AUDIT_SUBMITTED = "inquiry.submitted"
AUDIT_ANSWERED = "inquiry.answered"
AUDIT_CLOSED = "inquiry.closed"
NAME_MAX = 100
EMAIL_MAX = 254
_EMAIL = re.compile(r"[^@\s]+@[^@\s.]+(?:\.[^@\s.]+)+")


@dataclass(frozen=True, slots=True)
class Submission:
    """바깥에서 받은 접수 입력. `kind` 가 비면 선언한 종류의 첫째."""

    name: str
    body: str
    email: str = ""
    phone: str = ""
    kind: str = ""
    honeypot: str = ""  # 사람 눈에 안 보이는 칸 — 차 있으면 봇이다


@dataclass(frozen=True, slots=True)
class Clean:
    name: str
    email: str
    phone: str
    body: str
    kind: str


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
    if not email and not phone:
        problems.setdefault("email", ["required"])
        problems.setdefault("phone", ["required"])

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
    return Clean(name=name, email=email, phone=canonical, body=body, kind=kind)


def submit(
    submission: Submission, *, ip: str, principal: Principal | None = None
) -> Inquiry | None:
    """문의 하나를 접수한다. `principal` 이 있으면 `submitter_sub` 를 채운다(없으면 익명).

    `ip` 는 필수(빈 값은 `unknown` 한 칸)이고 같은 IP 가 창(기본 15분) 안에 한도(기본 5회)를 넘으면
    `RateLimited`. honeypot 이 차 있으면 시도엔 세고 아무것도 저장하지 않은 채 None 을 돌려준다
    (호출자는 정상과 같은 응답을 준다)."""
    if connection.in_atomic_block and not conf.allow_atomic():
        raise KitConfigError(
            "inquiry.submit 은 바깥 트랜잭션(atomic) 안에서 부를 수 없다 — 시도 셈이 바깥 롤백과 "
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
