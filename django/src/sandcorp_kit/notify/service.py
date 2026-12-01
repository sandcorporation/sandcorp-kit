"""`notify.send` — 알림 한 건을 쌓는다(spec/modules/notify.md 「보내기」).

업무 변경과 같은 트랜잭션에서 부른다. `Message` 와 Outbox 행이 함께 생기고, 보내는 일은 커밋 뒤
워커가 한다. 롤백되면 둘 다 없다.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping
from datetime import datetime

from django.db import IntegrityError, models, transaction

from sandcorp_kit.core import outbox
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.errors import InvalidArgs, NotFound
from sandcorp_kit.notify.delivery import TOPIC
from sandcorp_kit.notify.models import Message, Template

_VAR = re.compile(r"#\{([^{}]+)\}")


def render(text: str, values: Mapping[str, object]) -> str:
    """`#{이름}` 을 값으로 바꾼다. 빠진 변수가 있으면 `InvalidArgs`(발송 전 오류)."""
    missing = sorted({name for name in _VAR.findall(text) if name not in values})
    if missing:
        raise InvalidArgs(
            "템플릿 변수가 빠졌다", fields={f"vars.{name}": ["required"] for name in missing}
        )
    return _VAR.sub(lambda m: str(values[m.group(1)]), text)


def default_key(template_key: str, to: str, related: models.Model | None) -> str:
    """같은 (템플릿·수신자·대상)은 한 번만(spec/modules/notify.md 「채널별 정책」)."""
    label = "" if related is None else f"{related._meta.label_lower}:{related.pk}"
    raw = f"{template_key}|{to}|{label}"
    return raw if len(raw) <= 200 else "sha256:" + hashlib.sha256(raw.encode()).hexdigest()


def find_template(key: str) -> Template:
    found = Template.objects.filter(key=key).first()
    if found is None:
        raise NotFound(f"알림 템플릿이 없다: {key}")
    return found


def send(
    template_key: str,
    *,
    to: str,
    vars: Mapping[str, object] | None = None,
    due_at: datetime | None = None,
    related: models.Model | None = None,
    idempotency_key: str | None = None,
) -> Message:
    """알림 한 건. 같은 멱등 키가 이미 있으면 그 `Message` 를 돌려준다(중복 0)."""
    values = dict(vars or {})
    template = find_template(template_key)
    key = idempotency_key or default_key(template_key, to, related)
    subject = render(template.subject, values)
    body = render(template.body, values)
    at = now()
    with transaction.atomic():
        existing = Message.objects.filter(idempotency_key=key).first()
        if existing is not None:
            return existing
        message = Message(
            recipient=to,
            channel=template.channel,
            template=template,
            vars={k: str(v) for k, v in values.items()},
            subject=subject,
            body=body,
            due_at=due_at or at,
            idempotency_key=key,
            related_type="" if related is None else related._meta.label_lower,
            related_id="" if related is None else str(related.pk),
            created_at=at,
        )
        try:
            with transaction.atomic():
                message.save(force_insert=True)
        except IntegrityError:
            return Message.objects.filter(idempotency_key=key).get()
        outbox.enqueue(
            TOPIC,
            {"message_id": message.pk},
            idempotency_key=f"message:{message.pk}",
            due_at=message.due_at,
        )
        return message
