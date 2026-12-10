"""설정 점검 — `slack.api` http 계정의 `OPTIONS.API_BASE`(`kit_slack.E003`)."""

from collections.abc import Sequence

from django.apps import AppConfig
from django.core import checks

from sandcorp_kit.slack.conf import api_base_problem


@checks.register(checks.Tags.compatibility)
def check_api_base(
    app_configs: Sequence[AppConfig] | None = None, **kwargs: object
) -> list[checks.CheckMessage]:
    """계정마다 — 둔 `API_BASE` 가 뿌리 주소(https, 또는 로컬 http)여야 한다. 없으면 기본값."""
    from sandcorp_kit.core.ext import SlotMisconfigured, boundary
    from sandcorp_kit.slack.slots import api

    found: list[checks.CheckMessage] = []
    try:
        accounts = boundary.accounts_of(api, "http")
    except SlotMisconfigured:  # 구조 오류는 core 점검 몫
        return found
    for alias, entry in accounts.items():
        options = entry.get("OPTIONS", {}) if hasattr(entry, "get") else {}
        if not hasattr(options, "get") or options.get("API_BASE") is None:
            continue
        problem = api_base_problem(options.get("API_BASE"))
        if problem:
            found.append(
                checks.Error(
                    f"slack.api http 계정 {alias!r} 의 API_BASE 가 틀렸다: {problem}",
                    hint="SANDCORP_KIT['ADAPTERS']['slack.api']['http'][<계정>]['OPTIONS']"
                    "['API_BASE'] 를 https://호스트[:포트] 로(비우면 https://slack.com)",
                    id="kit_slack.E003",
                )
            )
    return found
