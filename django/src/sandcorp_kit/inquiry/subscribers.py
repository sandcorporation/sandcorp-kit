"""접수 사건 → 직원 알림(spec/modules/inquiry.md 「알림」).

`INQUIRY["NOTIFY"] = {"TEMPLATE": "<템플릿 키>", "TO": [...]}` 가 있으면 접수 사건마다 받는 이별로
`notify.send` 를 쌓는다 — 보내기는 notify 의 Outbox 가 한다(구독자 안에서 직접 보내지 않는다).
채널은 템플릿·`notify.channel` 라우팅이 정한다. 알림을 쌓지 못하면(템플릿 없음 등) 구독 행이
재시도·`dead` 로 가고 접수 행·사건은 그대로다.

**제목·본문·`vars` 에는 개인정보가 없다** — `id`·`kind`·`received_at`·관리 화면 주소(`ADMIN_URL`)뿐.
이 구독자는 이름·이메일·전화·본문 열을 읽지도 않는다(`values` 로 세 열만 읽는다).
"""

from __future__ import annotations

import hashlib

from django.apps import apps

from sandcorp_kit.core.errors import KitConfigError
from sandcorp_kit.core.events import EventEnvelope, subscriber
from sandcorp_kit.inquiry import conf
from sandcorp_kit.inquiry.events import RECEIVED
from sandcorp_kit.inquiry.models import Inquiry


def notify_key(inquiry_id: str, to: str) -> str:
    """받는 이별 알림 키 — 같은 사건이 다시 와도 알림은 한 건."""
    return f"inquiry.notify:{inquiry_id}:{hashlib.sha256(to.encode()).hexdigest()[:16]}"


@subscriber(RECEIVED, group="inquiry.notify")
def notify_staff(envelope: EventEnvelope) -> None:
    template, recipients = conf.notify_template(), conf.notify_to()
    if not template or not recipients:
        return  # 알림은 앱이 켠다
    if not apps.is_installed("sandcorp_kit.notify"):
        raise KitConfigError("INQUIRY['NOTIFY'] 는 notify 모듈이 필요하다")
    from sandcorp_kit.notify import service as notify_service

    inquiry_id = str(envelope.payload["id"])
    # 개인정보 열(봉인)은 읽지 않는다.
    row = Inquiry.objects.filter(pk=inquiry_id).values("pk", "kind", "received_at").first()
    if row is None:  # 보관 파기로 이미 지워졌다 — 알릴 것이 없다
        return
    link = conf.notify_admin_url()
    values = {
        "id": inquiry_id,
        "kind": row["kind"],
        "received_at": row["received_at"].isoformat(),
        "url": link.replace("{id}", inquiry_id) if link else "",
    }
    related = Inquiry(pk=inquiry_id)
    for to in recipients:
        notify_service.send(
            template,
            to=to,
            vars=values,
            related=related,
            idempotency_key=notify_key(inquiry_id, to),
        )
