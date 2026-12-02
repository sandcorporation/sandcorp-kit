"""IP 한도 카운터 — 창(분·일)마다 한 행, 원자 증가. 프로세스가 여럿이어도 같은 DB 를 센다."""

from __future__ import annotations

import hashlib
from datetime import timedelta

from django.conf import settings
from django.db import IntegrityError, transaction
from django.db.models import F

from public.models import Counter
from sandcorp_kit.core.clock import now


def ip_hash(ip: str) -> str:
    return hashlib.sha256(f"{settings.SECRET_KEY}:{ip}".encode()).hexdigest()[:24]


def hit(kind: str, ip: str, *, window: int, limit: int) -> int | None:
    """`kind`·IP 의 이번 창(초 단위 `window`) 횟수를 하나 올린다. 한도를 넘으면 다시 시도할 초,
    아니면 None."""
    at = now()
    stamp = int(at.timestamp())
    index = stamp // window
    key = f"{kind}:{ip_hash(ip)}:{index}"
    expires = at + timedelta(seconds=window * 2)
    with transaction.atomic():
        if not Counter.objects.filter(key=key).update(count=F("count") + 1):
            try:
                with transaction.atomic():
                    Counter.objects.create(key=key, count=1, expires_at=expires)
            except IntegrityError:
                Counter.objects.filter(key=key).update(count=F("count") + 1)
        count = Counter.objects.values_list("count", flat=True).get(key=key)
    if count <= limit:
        return None
    return max(1, (index + 1) * window - stamp)


def purge_expired() -> int:
    deleted, _ = Counter.objects.filter(expires_at__lte=now()).delete()
    return deleted
