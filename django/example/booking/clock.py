"""데모 시각 — `DEMO_NOW`(ISO 8601)가 있으면 그 시각에서 출발해 실제 시간만큼 흐른다(화면 캡처의
고정 시각 데이터, M8).

멈추지 않는 까닭: 키트 ID(ULID)·감사 순서가 시각을 쓴다. 멈추면 같은 밀리초 ID 가 무작위로
정렬돼 이력 순서가 흔들린다. 씨앗·서버가 다른 프로세스라 기준점은 `DEMO_STARTED`(유닉스 초,
띄우는 스크립트가 한 번 정한다)로 나눠 쓴다. 없으면 이 모듈을 처음 읽은 때.
"""

from __future__ import annotations

import os
import time
from datetime import datetime, timedelta

from django.utils import timezone

_LOADED = time.time()


class DemoClock:
    def now(self) -> datetime:
        raw = os.environ.get("DEMO_NOW", "")
        if not raw:
            return timezone.now()
        started = float(os.environ.get("DEMO_STARTED", "") or _LOADED)
        return datetime.fromisoformat(raw) + timedelta(seconds=time.time() - started)
