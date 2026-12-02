"""기동 점검 — WSGI·ASGI 가 앱을 내기 전에 돈다(`core.wsgi`·`core.asgi`)."""

from __future__ import annotations

from sandcorp_kit.core.errors import KitConfigError


def startup_problems() -> list[str]:
    """키트 점검의 오류(`kit_` id, ERROR 이상) — 설정만 본다(DB 태그 점검은 돌지 않는다)."""
    from django.core import checks

    return [
        f"{message.id}: {message.msg}"
        for message in checks.run_checks()
        if message.level >= checks.ERROR and str(message.id or "").startswith("kit_")
    ]


def refuse_misconfigured() -> None:
    """구성 오류면 `KitConfigError` — 기동하지 않는다."""
    found = startup_problems()
    if found:
        raise KitConfigError("키트 구성 오류로 기동하지 않는다:\n" + "\n".join(found))
