"""설정 점검 — `MAILBOX` 필수 설정(`kit_mailbox.E001`)·`mailbox.provider` http 계정의 클라이언트 키
(반쪽 쌍 `E002`·쌍 없음 `W001`)·운영에서 바꾼 `ENDPOINTS`(`E003` — 기동 거부)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import cast

from django.apps import AppConfig
from django.core import checks

from sandcorp_kit.core.errors import KitConfigError
from sandcorp_kit.mailbox import conf

REQUIRED = ("REDIRECT_URI", "RETURN_URL")
# 공급자마다 키 한 쌍 — 쓰는 공급자만 있으면 된다(Google 만 쓰는 곳은 Microsoft 쌍이 없다).
KEY_PAIRS = {
    "GOOGLE": ("GOOGLE_CLIENT_ID", "GOOGLE_CLIENT_SECRET"),
    "MICROSOFT": ("MICROSOFT_CLIENT_ID", "MICROSOFT_CLIENT_SECRET"),
}


@checks.register(checks.Tags.compatibility)
def check_required(
    app_configs: Sequence[AppConfig] | None = None, **kwargs: object
) -> list[checks.CheckMessage]:
    """`SANDCORP_KIT["MAILBOX"]` 의 콜백 주소·돌아갈 주소가 있어야 한다."""
    try:
        section = conf.section()
    except KitConfigError as error:
        return [checks.Error(str(error), id="kit_mailbox.E001")]
    return [
        checks.Error(
            f"SANDCORP_KIT['MAILBOX']['{name}'] 이 없다",
            hint="spec/modules/mailbox.md 「이름 모음」 — 빈 문자열이 아닌 글을 둔다",
            id="kit_mailbox.E001",
        )
        for name in REQUIRED
        if not isinstance(section.get(name), str) or not section.get(name)
    ]


def _http_accounts() -> dict[str, Mapping[str, object]]:
    """`http` 어댑터를 쓰는 계정(`ADAPTERS` 에 있는 것과 `SLOTS` 가 가리키는 것)."""
    from sandcorp_kit.core.conf import kit_settings
    from sandcorp_kit.core.ext import boundary
    from sandcorp_kit.mailbox.slots import provider

    accounts: dict[str, Mapping[str, object]] = dict(boundary.accounts_of(provider, "http"))
    bound = kit_settings().get("SLOTS", {})
    if isinstance(bound, Mapping) and bound.get(provider.name) is not None:
        name, alias = boundary.parse_binding(provider, "", bound[provider.name])
        if name == "http":
            accounts.setdefault(alias, {})
    return accounts


@checks.register(checks.Tags.compatibility)
def check_account(
    app_configs: Sequence[AppConfig] | None = None, **kwargs: object
) -> list[checks.CheckMessage]:
    """`http` 계정마다 `OPTIONS` 에 공급자 키 쌍(ID·secret) 하나 이상, 반쪽 쌍은 없다."""
    from sandcorp_kit.core.ext import SlotMisconfigured

    found: list[checks.CheckMessage] = []
    try:
        accounts = _http_accounts()
    except SlotMisconfigured:  # 구조 오류는 core 점검 몫
        return found
    for alias, entry in accounts.items():
        options = entry.get("OPTIONS", {}) if hasattr(entry, "get") else {}
        have = options if hasattr(options, "get") else {}

        def present(
            name: str, have: Mapping[str, object] = cast(Mapping[str, object], have)
        ) -> bool:
            value = have.get(name)
            return isinstance(value, str) and bool(value)

        complete = 0
        half: list[checks.CheckMessage] = []
        for pair in KEY_PAIRS.values():
            flags = [present(name) for name in pair]
            complete += all(flags)
            half.extend(
                checks.Error(
                    f"mailbox.provider http 계정 {alias!r} 의 OPTIONS 에 {name} 이 없다",
                    hint="SANDCORP_KIT['ADAPTERS']['mailbox.provider']['http'][<계정>]['OPTIONS'] "
                    "에 공급자마다 CLIENT_ID·CLIENT_SECRET 한 쌍을 둔다",
                    id="kit_mailbox.E002",
                )
                for name, flag in zip(pair, flags, strict=True)
                if any(flags) and not flag
            )
        found.extend(half)
        if not complete and not half:
            found.append(
                checks.Warning(
                    f"mailbox.provider http 계정 {alias!r} 의 OPTIONS 에 클라이언트 키가 없다",
                    hint="메일함 연결이 꺼진다(연결 시작은 mailbox_not_configured). 켜려면 "
                    "GOOGLE_CLIENT_ID·GOOGLE_CLIENT_SECRET 또는 MICROSOFT_CLIENT_ID·"
                    "MICROSOFT_CLIENT_SECRET 한 쌍 이상",
                    id="kit_mailbox.W001",
                )
            )
    return found


@checks.register(checks.Tags.compatibility)
def check_endpoints(
    app_configs: Sequence[AppConfig] | None = None, **kwargs: object
) -> list[checks.CheckMessage]:
    """`ENDPOINTS` 가 기본값과 다르면 `DEBUG`·`DEMO_MODE`·`ALLOW_FAKE`(시험은 `TESTING`) 중 하나가
    켜져 있어야 한다 — 아니면 에러라 기동하지 않는다(운영이 공급자 주소를 바꾸지 못한다)."""
    from sandcorp_kit.mailbox.providers import HttpProvider

    try:
        changed = conf.endpoint_overrides()
    except KitConfigError as error:
        return [checks.Error(str(error), id="kit_mailbox.E003")]
    different = sorted(
        name
        for name, url in changed.items()
        if conf.differs_from_default(name, url, HttpProvider.endpoints[name])
    )
    if not different or conf.fake_allowed():
        return []
    return [
        checks.Error(
            f"SANDCORP_KIT['MAILBOX']['ENDPOINTS'] 가 기본값이 아니다({', '.join(different)}) — "
            "DEBUG·DEMO_MODE·ALLOW_FAKE 가 모두 꺼진 운영에서는 공급자 주소를 바꿀 수 없다",
            hint="운영 settings 에서 ENDPOINTS 를 뺀다(검토 환경만 DEMO_MODE·ALLOW_FAKE)",
            id="kit_mailbox.E003",
        )
    ]
