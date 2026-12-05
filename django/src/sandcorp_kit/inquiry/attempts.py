"""접수 시도 셈 — IP 해시·창마다 한 행을 원자 증가(spec/modules/inquiry.md 「스팸 제한」).

프로세스가 여럿이어도 같은 DB 를 센다. 셈은 접수 트랜잭션보다 먼저 자동 커밋으로 끝나야 입력 오류로
접수가 롤백돼도 남는다(그래서 `service.submit` 은 바깥 `atomic` 안 호출을 거부한다).
원본 IP 는 이 모듈 어디에도 저장·기록·오류에 싣지 않는다 — HMAC 24자만 키에 들어간다.
"""

from __future__ import annotations

import hashlib
import hmac
from datetime import timedelta

from django.conf import settings
from django.db import transaction
from django.db.models import F

from sandcorp_kit.core.clock import now
from sandcorp_kit.core.scoped import scoped_bulk_create
from sandcorp_kit.inquiry import conf
from sandcorp_kit.inquiry.models import SubmitAttempt

UNKNOWN_IP = "unknown"
DIGEST_LENGTH = 24


def ip_digest(ip: str) -> str:
    """IP 의 HMAC(`SECRET_KEY` + 고정 문자열) 앞 24자. 빈 값은 `unknown` 한 칸."""
    key = hashlib.sha256(b"sandcorp-kit:inquiry:ip:" + settings.SECRET_KEY.encode()).digest()
    text = ip.strip() or UNKNOWN_IP
    return hmac.new(key, text.encode(), hashlib.sha256).hexdigest()[:DIGEST_LENGTH]


def hit(ip: str) -> int | None:
    """이 IP 의 이번 창 횟수를 하나 올린다. 한도(`MAX`)를 넘으면 다시 시도할 초, 아니면 None.

    ① 행이 없으면 만든다(`INSERT` 가 유일 충돌이면 무시 — 자기 문장 하나로 바로 끝난다)
    ② `UPDATE … count = count + 1`(같은 행은 줄을 서서 차례로) ③ 올린 뒤의 값을 읽는다.
    ①을 ②③과 한 트랜잭션에 묶으면 MySQL(REPEATABLE READ)에서 유일 충돌한 요청들이 모두 공유 잠금을
    쥔 채 배타 잠금을 기다려 교착(1213)한다 — 그래서 ①은 따로 끝낸다(자동 커밋이 이 모듈의 계약)."""
    window, limit = conf.limit_window(), conf.limit_max()
    at = now()
    stamp = int(at.timestamp())
    index = stamp // window
    key = f"{ip_digest(ip)}:{index}"
    fresh = SubmitAttempt(key=key, count=0, expires_at=at + timedelta(seconds=window * 2))
    scoped_bulk_create(SubmitAttempt, [fresh], ignore_conflicts=True)
    with transaction.atomic():
        SubmitAttempt.objects.filter(key=key).update(count=F("count") + 1)
        count = SubmitAttempt.objects.values_list("count", flat=True).get(key=key)
    if count <= limit:
        return None
    return max(1, (index + 1) * window - stamp)


def purge_expired() -> int:
    """만료한 행(문맥 테넌트의 것)을 지운다."""
    deleted, _ = SubmitAttempt.objects.filter(expires_at__lte=now()).delete()
    return deleted
