"""저장소 설정의 기동 검사."""

from __future__ import annotations

from typing import Any

from django.core import checks

from sandcorp_kit.core.errors import KitConfigError
from sandcorp_kit.storage import signing


@checks.register()
def check_public_base_url(**kwargs: Any) -> list[checks.CheckMessage]:
    try:
        signing.public_base_url()
    except KitConfigError as exc:
        return [
            checks.Error(
                str(exc),
                hint='SANDCORP_KIT["STORAGE"]["PUBLIC_BASE_URL"] = "https://example.test"'
                " (상대 주소를 쓰려면 비운다)",
                id="kit_storage.E001",
            )
        ]
    return []
