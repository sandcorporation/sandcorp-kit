"""설정 점검 — `SLACK` 필수 설정(`kit_slack.E001`)·`slack.api` http 계정의 `CLIENT_ID`·
`CLIENT_SECRET`(`E002`)·`API_BASE`(`E003`)."""

from collections.abc import Mapping, Sequence

from django.apps import AppConfig
from django.core import checks

from sandcorp_kit.core.errors import KitConfigError
from sandcorp_kit.slack.conf import (
    TEXT_KEYS,
    api_base_problem,
    card_expires_after,
    slack_settings,
    texts_problems,
)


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


@checks.register(checks.Tags.compatibility)
def check_texts(
    app_configs: Sequence[AppConfig] | None = None, **kwargs: object
) -> list[checks.CheckMessage]:
    """`SLACK["TEXTS"]` 는 알려진 열쇠(`conf.TEXT_KEYS`)만, 값은 비지 않은 글이다."""
    return [
        checks.Error(
            f"SANDCORP_KIT['SLACK']['TEXTS'] 가 틀렸다: {problem}",
            hint=f"쓸 수 있는 열쇠: {', '.join(TEXT_KEYS)} (spec/modules/slack.md 「설정」)",
            id="kit_slack.E004",
        )
        for problem in texts_problems()
    ]


@checks.register(checks.Tags.compatibility)
def check_card_expiry(
    app_configs: Sequence[AppConfig] | None = None, **kwargs: object
) -> list[checks.CheckMessage]:
    """`SLACK["CARD_EXPIRES_AFTER"]` 는 `'2h'`·`'30m'` 같은 글(없으면 만료 없음)."""
    try:
        card_expires_after()
    except KitConfigError as error:
        return [
            checks.Error(
                str(error),
                hint="<정수><s|m|h|d> 꼴(0 은 안 된다), 없으면 만료 없음",
                id="kit_slack.E005",
            )
        ]
    return []


REQUIRED = ("SIGNING_SECRET", "REDIRECT_URI")
ACCOUNT_REQUIRED = ("CLIENT_ID", "CLIENT_SECRET")


@checks.register(checks.Tags.compatibility)
def check_required(
    app_configs: Sequence[AppConfig] | None = None, **kwargs: object
) -> list[checks.CheckMessage]:
    """`SANDCORP_KIT["SLACK"]` 의 서명 키·콜백 주소가 있어야 한다."""
    section = slack_settings()
    return [
        checks.Error(
            f"SANDCORP_KIT['SLACK']['{name}'] 이 없다",
            hint="spec/modules/slack.md 「설정」 — 빈 문자열이 아닌 글을 둔다",
            id="kit_slack.E001",
        )
        for name in REQUIRED
        if not isinstance(section.get(name), str) or not section.get(name)
    ]


@checks.register(checks.Tags.compatibility)
def check_account(
    app_configs: Sequence[AppConfig] | None = None, **kwargs: object
) -> list[checks.CheckMessage]:
    """`http` 어댑터를 쓰는 계정마다 `OPTIONS` 에 `CLIENT_ID`·`CLIENT_SECRET`(계정 옵션 한 자리)."""
    from sandcorp_kit.core.conf import kit_settings
    from sandcorp_kit.core.ext import SlotMisconfigured, boundary
    from sandcorp_kit.slack.slots import api

    found: list[checks.CheckMessage] = []
    try:
        accounts = dict(boundary.accounts_of(api, "http"))
        bound = kit_settings().get("SLOTS", {})
        if isinstance(bound, Mapping) and bound.get(api.name) is not None:
            name, alias = boundary.parse_binding(api, "", bound[api.name])
            if name == "http":
                accounts.setdefault(alias, {})
    except SlotMisconfigured:  # 구조 오류는 core 점검 몫
        return found
    for alias, entry in accounts.items():
        options = entry.get("OPTIONS", {}) if hasattr(entry, "get") else {}
        have = options if hasattr(options, "get") else {}
        for name in ACCOUNT_REQUIRED:
            value = have.get(name)
            if not isinstance(value, str) or not value:
                found.append(
                    checks.Error(
                        f"slack.api http 계정 {alias!r} 의 OPTIONS 에 {name} 이 없다",
                        hint="SANDCORP_KIT['ADAPTERS']['slack.api']['http'][<계정>]['OPTIONS'] "
                        "에 CLIENT_ID·CLIENT_SECRET 을 둔다",
                        id="kit_slack.E002",
                    )
                )
    return found
