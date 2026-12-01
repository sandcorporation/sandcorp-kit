"""데모 시각 — `DEMO_NOW`(ISO 8601)가 있으면 그 시각에 멈춘다(화면 캡처의 고정 시각 데이터, M8)."""

from __future__ import annotations

import os
from datetime import datetime

from django.utils import timezone


class DemoClock:
    def now(self) -> datetime:
        raw = os.environ.get("DEMO_NOW", "")
        return datetime.fromisoformat(raw) if raw else timezone.now()
