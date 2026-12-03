"""가짜 저장소 바이트(프로세스 메모리 `STORE`)의 상한과 회수 — 공개 데모(K33).

앱·워커는 별도 프로세스라 워커가 초기화·만료 정리로 파일 행을 지워도 앱의 바이트는 남는다.
그래서 각 프로세스가 **자기 `STORE` 를 DB 의 살아 있는 파일 행과 대조해** 주인 없는 바이트를
버린다(앱은 요청 중 일정 간격으로, 워커는 정리 작업에서). 총량에는 상한이 있어 가득 차면 새 업로드를
거부한다.
"""

from __future__ import annotations

import logging
import time

from public import conf
from public.errors import DemoFull
from sandcorp_kit.storage.fake import STORE
from sandcorp_kit.storage.models import StoredFile

log = logging.getLogger("public.memory")
INTERVAL = 60.0  # 앱이 요청 중에 회수를 도는 간격(초)
_last = float("-inf")  # 아직 돈 적 없음 — 부팅 뒤 60초 안에도 첫 요청에서 돈다


def used() -> int:
    return sum(len(data) for data, _ in list(STORE.values()))


def reclaim() -> int:
    """살아 있는 파일 행이 없는 바이트를 버린다 — 버린 수.

    `STORE` 키를 **먼저** 찍고 그다음 DB 를 읽는다: 바이트는 행이 만들어진 뒤에야 놓이므로, 찍을 때
    있던 바이트의 행은 DB 를 읽을 때도 있다(그 사이에 지워진 것만 버려진다).
    """
    snapshot = list(STORE)
    live: set[str] = set()
    rows = StoredFile._base_manager.exclude(  # check_tenancy: allow — 모든 테넌트의 파일
        status=StoredFile.Status.DELETED
    ).values_list("key", "incoming_key")
    for key, incoming in rows:
        live.update((key, incoming))
    dropped = 0
    for entry in snapshot:
        if entry[1] not in live and STORE.pop(entry, None) is not None:
            dropped += 1
    return dropped


def reclaim_if_due() -> None:
    """요청 처리 중 부른다. 간격이 지났을 때만 돌고, 실패해도 요청을 막지 않는다."""
    global _last
    at = time.monotonic()
    if at - _last < INTERVAL:
        return
    _last = at
    try:
        reclaim()
    except Exception as error:  # 정리 실패가 요청을 막지 않는다 — 종류 이름만 남긴다
        log.error("가짜 저장소 회수 실패: %s", type(error).__name__)


def forget_last_run() -> None:
    """시험용 — 다음 요청에서 바로 회수가 돌게 한다."""
    global _last
    _last = float("-inf")


def ensure_room(extra: int = 0) -> None:
    """총량이 상한을 넘으면(회수 뒤에도) `DemoFull`."""
    limit = conf.limits().max_store_bytes
    if used() + extra <= limit:
        return
    reclaim()
    if used() + extra > limit:
        raise DemoFull(
            "체험 공간의 저장 용량이 가득 찼다 — 잠시 뒤에 다시 시도한다", retry_after=600
        )
