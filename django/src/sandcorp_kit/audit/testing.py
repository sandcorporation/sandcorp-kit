"""감사 시험 도구 — 운영 코드는 import 하지 않는다.

§4 M4 「추가만」: 보관 기간 파기 밖에서 지우는 것은 여기의 시험 전용 길뿐이다.
"""

from __future__ import annotations

from django.db.models import QuerySet

from sandcorp_kit.audit.models import AuditChainHead, AuditEvent
from sandcorp_kit.audit.security import security_connection


def forget_committed_security_log() -> None:
    """시험 전용. 별도 연결로 커밋된 보안 기록·사슬 머리를 지운다(시험 롤백과 무관하게 남는다).

    시험 트랜잭션이 잡은 행을 건드리지 않게 잠그지 않는 읽기로 pk 를 모은 뒤 pk 로만 지운다.
    """
    with security_connection() as alias:
        events = AuditEvent.objects.using(alias)
        ids = list(events.filter(kind=AuditEvent.Kind.SECURITY).values_list("pk", flat=True))
        heads = AuditChainHead.objects.using(alias)
        chains = list(heads.filter(chain__startswith="security:").values_list("pk", flat=True))
        if ids:
            QuerySet.delete(events.filter(pk__in=ids))
        if chains:
            heads.filter(pk__in=chains).delete()
