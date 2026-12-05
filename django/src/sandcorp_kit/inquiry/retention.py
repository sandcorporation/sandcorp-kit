"""보관 정책 `inquiry.keep`(spec/modules/inquiry.md 「보관」) — 접수 시각 기준 1년(기본)이 지난
문의를 지우고, 딸린 행도 같이 지운다.

딸린 행:
- 모듈이 아는 것 — 그 문의에 묶인 notify `Message`(접수 알림·답장; `related` 로 찾는다).
- **앱이 더하는 것** — 문의의 사본·파생물을 다른 표에 두는 앱(예: AI 초안 흐름이 본문을 복사한
  표)은 어댑터가 `LINKS` 에 함수를 **사본을 만드는 변경과 같은 변경에서** 더한다. 함수는 문의를 받아
  파기할 행(`DeleteRows`·`ScrubRows`·`DeleteFiles`)을 돌려주고, 파기 원장 줄에 연결 종류(모델)별로
  남는다. 모듈은 앱의 표를 import 하지 않는다(의존 방향은 어댑터 → 모듈).

    from sandcorp_kit.inquiry.retention import LINKS

    def drafts_of(inquiry):
        return [ScrubRows(Draft.objects.filter(inquiry_id=inquiry.pk), {"text": ""})]

    LINKS.register("booking.drafts", drafts_of)   # 앱 ready() 에서
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from typing import cast

from django.apps import apps
from django.db import models

from sandcorp_kit.core.conf import kit_settings
from sandcorp_kit.core.ext import Registry
from sandcorp_kit.core.ext.registry import code_identity
from sandcorp_kit.inquiry.models import Inquiry
from sandcorp_kit.privacy.retention import DeleteRows, Linked, RetentionPolicy, register

NAME = "inquiry.keep"
DEFAULT_PERIOD = "1y"

type LinksOf = Callable[[Inquiry], Iterable[Linked]]

# 이름(앱이 고른 점 이름) → 문의의 딸린 행을 돌려주는 함수. 앱 적재 때만 등록한다(봉인).
LINKS: Registry[str, LinksOf] = Registry("inquiry.retention_links", identity=code_identity)


def period() -> str:
    """보존 기간(`INQUIRY["RETENTION"]`, 기본 1년)."""
    section = cast(Mapping[str, object], kit_settings().get("INQUIRY", {}))
    return str(section.get("RETENTION", DEFAULT_PERIOD))


def messages_of(inquiry: Inquiry) -> models.QuerySet[models.Model]:
    """그 문의에 묶인 notify `Message` — 접수 알림과 답장(재전송·옛 메일 포함)."""
    from sandcorp_kit.notify.models import Message

    return Message.objects.filter(
        related_type=Inquiry._meta.label_lower, related_id=str(inquiry.pk)
    )


def subject_links(inquiry: models.Model) -> Iterable[Linked]:
    assert isinstance(inquiry, Inquiry)
    if apps.is_installed("sandcorp_kit.notify"):
        yield DeleteRows(messages_of(inquiry))
    for extra in LINKS.all().values():
        yield from extra(inquiry)


def policy() -> RetentionPolicy:
    return RetentionPolicy(
        NAME,
        Inquiry,
        basis_field="received_at",
        period=period(),
        action="delete",
        subject_links=subject_links,
    )


def register_policy() -> None:
    """앱 `ready()` 가 부른다 — 주기 작업(`kit_jobs`)이 없으면 M13 의 등록 오류."""
    register(policy())
