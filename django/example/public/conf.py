"""공개 데모(K33, D5) 설정 — `SANDCORP_KIT["DEMO_PUBLIC"]`. 없으면 이 앱은 아무것도 하지 않는다."""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from typing import cast

from django.utils import timezone

from sandcorp_kit.core.clock import now
from sandcorp_kit.core.conf import kit_settings

# 기본 한도(K33 ③).
WRITE_PER_MINUTE = 30
UPLOAD_MAX_BYTES = 1024 * 1024
UPLOADS_PER_DAY = 20
PDF_PER_MINUTE = 5
VISITOR_TTL_SECONDS = 2 * 60 * 60
MAX_VISITORS = 200
PDF_RESERVE_BYTES = 1024 * 1024  # PDF 한 건이 더할 바이트의 예약분(만들기 전 상한 계산)
MAX_STORE_BYTES = 256 * 1024 * 1024  # 가짜 저장소(프로세스 메모리)가 가질 수 있는 총 바이트
RESET_CRON = "0 4 * * *"
RESET_TZ = "Asia/Seoul"
COOKIE = "demo_visitor"
# 공용 체험 계정(역할별) — 이름 → 화면에 보일 이름. 비밀번호는 공개다(가짜 데이터만 있다).
ACCOUNTS = {
    "owner": "원장",
    "director": "관리자",
    "teacher": "강사",
    "viewer": "열람자",
}
# 끈 입구(K33 ③) — 가입·비밀번호 변경·재설정·소셜 로그인·클라이언트 등록.
BLOCKED_PREFIXES = (
    "/kit/auth/password",
    "/kit/auth/social/",
    "/kit/auth/signup",
    "/signup",
    "/register",
    "/oauth/register",
)


@dataclass(frozen=True, slots=True)
class Limits:
    write_per_minute: int
    upload_max_bytes: int
    uploads_per_day: int
    pdf_per_minute: int
    pdf_reserve_bytes: int
    visitor_ttl: int
    max_visitors: int
    max_store_bytes: int
    password: str


def section() -> Mapping[str, object] | None:
    value = kit_settings().get("DEMO_PUBLIC")
    return cast(Mapping[str, object], value) if isinstance(value, Mapping) else None


def enabled() -> bool:
    return section() is not None


def seed_day() -> date | None:
    """시드 날짜의 기준 — 공개 모드가 실제 시계로 돌 때의 오늘(서울). 아니면 None(고정 날짜 자료).

    `DEMO_NOW`(화면 캡처용 고정 시각)가 있으면 기준선이 고정 자료를 가정하므로 None 이다.
    """
    if not enabled() or os.environ.get("DEMO_NOW"):
        return None
    return timezone.localtime(now()).date()


def limits() -> Limits:
    raw = section() or {}

    def number(name: str, default: int) -> int:
        return int(cast(int, raw.get(name, default)))

    return Limits(
        write_per_minute=number("WRITE_PER_MINUTE", WRITE_PER_MINUTE),
        upload_max_bytes=number("UPLOAD_MAX_BYTES", UPLOAD_MAX_BYTES),
        uploads_per_day=number("UPLOADS_PER_DAY", UPLOADS_PER_DAY),
        pdf_per_minute=number("PDF_PER_MINUTE", PDF_PER_MINUTE),
        pdf_reserve_bytes=number("PDF_RESERVE_BYTES", PDF_RESERVE_BYTES),
        visitor_ttl=number("VISITOR_TTL_SECONDS", VISITOR_TTL_SECONDS),
        max_visitors=number("MAX_VISITORS", MAX_VISITORS),
        max_store_bytes=number("MAX_STORE_BYTES", MAX_STORE_BYTES),
        password=str(raw.get("PASSWORD", "demo-pass-1234")),
    )
