"""LiteLLM 가격 목록 원천 — `fetch()` 가 목록을 우리 단가 꼴(USD / 100만 토큰)로 바꾼다.

계정 옵션 `URL`(운영자가 넣는다 — 코드에 고정하지 않음). 전송은 `configured` 전송기로만 한다.
이름은 목록의 `model`(접두 `provider/` 가 있으면 `provider:model`)과
`litellm_provider:model` 둘로 낸다.
"""

from __future__ import annotations

from collections.abc import Mapping
from decimal import Decimal, InvalidOperation
from typing import ClassVar, cast

from sandcorp_kit.core.errors import KitConfigError, Transient
from sandcorp_kit.core.ext import AccountRef
from sandcorp_kit.core.ext.adapter import Adapter
from sandcorp_kit.core.outbound.address import parse
from sandcorp_kit.core.outbound.errors import OutboundFailed, OutboundRefused
from sandcorp_kit.core.outbound.transport import Transmitter, configured
from sandcorp_kit.core.outbound.wire import Limits, Network
from sandcorp_kit.usage.pricing import Price

_MILLION = Decimal(1_000_000)
_STEP = Decimal("0.000001")
# 목록은 1MiB 를 넘는다(`Limits.API` 는 모자란다).
LIST_LIMITS = Limits(3.0, 30.0, 8 * 1024 * 1024, 0)


def _per_million(value: object) -> Decimal | None:
    if isinstance(value, bool) or not isinstance(value, int | float | str):
        return None
    try:
        return (Decimal(str(value)) * _MILLION).quantize(_STEP)
    except InvalidOperation:
        return None


def parse_list(data: object) -> dict[str, Price]:
    """LiteLLM 목록(JSON 객체) → 단가 표. 입력·출력 단가가 없는 항목(예: 이미지 모델)은 뺀다."""
    if not isinstance(data, dict):
        raise Transient("LiteLLM 가격 목록이 객체가 아니다")
    found: dict[str, Price] = {}
    for name, raw in cast(dict[str, object], data).items():
        if not isinstance(raw, dict):
            continue
        entry = cast(dict[str, object], raw)
        given = _per_million(entry.get("input_cost_per_token"))
        out = _per_million(entry.get("output_cost_per_token"))
        if given is None or out is None:
            continue
        cached = _per_million(entry.get("cache_read_input_token_cost"))
        unit = Price(given, out, given if cached is None else cached)
        provider, slash, model = name.partition("/")
        if slash:
            found[f"{provider}:{model}"] = unit
        else:
            found.setdefault(name, unit)
            owner = entry.get("litellm_provider")
            if isinstance(owner, str) and owner:
                found[f"{owner}:{name}"] = unit
    return found


class LitellmPriceSource(Adapter):
    name: ClassVar[str] = "litellm"
    fake: ClassVar[bool] = False
    required_options: ClassVar[frozenset[str]] = frozenset({"URL"})

    def __init__(
        self,
        options: Mapping[str, object],
        *,
        account: AccountRef,
        transport: Transmitter | None = None,
    ) -> None:
        super().__init__(options, account=account)
        self.transport = transport

    @staticmethod
    def transmitter(
        options: Mapping[str, object], *, network: Network | None = None
    ) -> Transmitter:
        url = parse(str(options.get("URL", "")))
        return configured(
            "usage.litellm", origins=[url.origin], limits=LIST_LIMITS, network=network
        )

    def fetch(self) -> dict[str, Price]:
        try:
            if self.transport is None:
                self.transport = self.transmitter(self.options)
            reply = self.transport.fetch(self.option("URL"))
        except OutboundRefused as error:
            raise KitConfigError(
                f"LiteLLM 가격 목록 호출을 관문이 거부했다: {error.reason}"
            ) from error
        except OutboundFailed as error:
            raise Transient(f"연결 실패: {error.stage}/{error.reason}") from error
        if reply.status != 200:
            raise Transient(f"HTTP {reply.status}")
        return parse_list(reply.json())
