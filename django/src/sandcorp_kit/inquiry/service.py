"""접수(spec/modules/inquiry.md 「접수」) — 모든 접수의 입구는 `submit` 한 곳이다.

검증(본문 길이는 봉인 전 평문으로) → 저장(이름·이메일·전화·본문은 봉인) → 감사 `inquiry.submitted`
(id 만)를 한 트랜잭션으로 한다. IP 한도·honeypot·사건은 뒤 티켓(Q03·Q04)이 이 함수 안에 더한다.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from django.apps import apps
from django.db import transaction

from sandcorp_kit.core.clock import now
from sandcorp_kit.core.errors import Rejected
from sandcorp_kit.core.phone import InvalidPhone, parse
from sandcorp_kit.core.principal import Principal
from sandcorp_kit.inquiry import conf
from sandcorp_kit.inquiry.models import Inquiry
from sandcorp_kit.inquiry.states import INQUIRIES

AUDIT_SUBMITTED = "inquiry.submitted"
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


def submit(submission: Submission, *, ip: str, principal: Principal | None = None) -> Inquiry:
    """문의 하나를 접수한다. `principal` 이 있으면 `submitter_sub` 를 채운다(없으면 익명).

    `ip` 는 받아 두기만 한다 — 한도는 Q03 이 이 인자로 센다."""
    del ip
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
        _audit(created)
    return created


def _audit(inquiry: Inquiry) -> None:
    if not apps.is_installed("sandcorp_kit.audit"):
        return
    from sandcorp_kit.audit.record import record_change

    # 개인정보가 감사에 들어가지 않게 id·종류만 싣는다(값 diff 를 남기지 않는다).
    record_change(
        AUDIT_SUBMITTED,
        target_type="inquiry",
        target_id=inquiry.pk,
        changes={},
        meta={"kind": inquiry.kind},
    )
