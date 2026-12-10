"""카드 종류 등록(spec/modules/slack.md 「처리기 등록·카드」) — 카드 모양과 단추 뜻은 앱 몫이다.

```python
slack.register_card_kind("order", prefix="order", handle=fn, render=fn)   # 앱 ready
# handle(ctx) -> str    ctx = CardAction(tenant, membership, principal, target_kind, ...)
# render(tenant, target_id) -> CardView(state, text, blocks)    # 지금 상태를 읽는다
```
`action_id` 는 `<접두사>:<동작>` 꼴이다. 접두사는 카드 종류마다 하나고 종류끼리 겹치지 않는다.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING

from django.core.exceptions import ImproperlyConfigured

from sandcorp_kit.core.ext.registry import Registry, code_identity

if TYPE_CHECKING:
    from sandcorp_kit.core.models import Membership, Tenant
    from sandcorp_kit.core.principal import Principal


@dataclass(frozen=True, slots=True)
class CardView:
    """`render` 의 결과 — `state` 는 `SlackCard.last_state` 에 남는 글, `blocks` 는 Block Kit."""

    state: str
    text: str
    blocks: Sequence[Mapping[str, object]] = ()


@dataclass(frozen=True, slots=True)
class CardAction:
    """처리기가 받는 한 번의 단추 눌림. 스코프 검사는 앱 처리기 몫이다(`principal.scopes`)."""

    tenant: Tenant
    membership: Membership
    principal: Principal
    target_kind: str
    target_id: str
    action: str


@dataclass(frozen=True, slots=True)
class CardKind:
    name: str
    prefix: str
    handle: Callable[[CardAction], str]
    render: Callable[[Tenant, str], CardView]


def _identity(kind: CardKind) -> object:
    return (kind.name, kind.prefix, code_identity(kind.handle), code_identity(kind.render))


def _validate(name: str, kind: CardKind) -> None:
    if not name or name != kind.name:
        raise ImproperlyConfigured(f"카드 종류 이름이 틀렸다: {name!r}")
    if not kind.prefix or ":" in kind.prefix:
        raise ImproperlyConfigured(f"카드 종류 {name}: 접두사는 비지 않고 ':' 이 없다")
    if not callable(kind.handle) or not callable(kind.render):
        raise ImproperlyConfigured(f"카드 종류 {name}: handle·render 는 함수다")
    for other in CARD_KINDS.all().values():
        if other.prefix == kind.prefix and other.name != name:
            raise ImproperlyConfigured(
                f"카드 종류 {name}: 접두사 {kind.prefix!r} 가 {other.name} 와 겹친다"
            )


# 카드 종류 이름 → 종류. 앱 `ready` 에서 등록한다(봉인 뒤 등록은 거부).
CARD_KINDS: Registry[str, CardKind] = Registry(
    "slack.card_kinds", identity=_identity, validate=_validate
)


def register_card_kind(
    name: str,
    *,
    prefix: str,
    handle: Callable[[CardAction], str],
    render: Callable[[Tenant, str], CardView],
) -> CardKind:
    """카드 종류를 등록한다. `handle` 은 DB 만 쓴다 — 처리기·감사·다시 그리기 줄 쌓기가 한 트랜잭션이라
    재시도가 DB 효과·Outbox 줄을 두 번 내지 않는다. 외부 효과(Slack·HTTP)는 같은 트랜잭션에서 Outbox 줄로
    쌓거나 멱등이어야 한다(롤백이 되돌리지 못한다)."""
    kind = CardKind(name, prefix, handle, render)
    CARD_KINDS.register(name, kind)
    return kind


def kind_for_prefix(prefix: str) -> CardKind | None:
    for kind in CARD_KINDS.all().values():
        if kind.prefix == prefix:
            return kind
    return None
