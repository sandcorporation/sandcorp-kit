"""카드 종류 등록(spec/modules/slack.md 「처리기 등록·카드」) — 카드 모양과 단추 뜻은 앱 몫이다.

```python
slack.register_card_kind("order", prefix="order", handle=fn, render=fn)   # 앱 ready
# handle(ctx) -> str | CardResult    ctx = CardAction(tenant, membership, principal, ...)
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
class CardResult:
    """`handle` 가 문자열 대신 돌려줄 수 있는 결과 — 본인 답·다시 그리지 않음.

    - `state` — 바뀐 상태(감사 `slack.action` 의 `state`). `None` 이면 **바뀐 것 없음**이라 카드를
      다시 그리지 않는다(`chat.update` 0회) — url 단추([웹에서 열기] 등)도 Slack 이 눌림으로 알린다.
    - `reply` — 누른 사람에게만 보일 글(비면 없음). 처리기·감사·다시 그리기와 **같은 트랜잭션**에서
      Outbox `slack.reply` 줄로 쌓여 커밋된 뒤 한 번 나간다 — `Rejected` 를 올릴 때와 달리
      처리기 효과는 되돌아가지 않는다.

    문자열 `state` 만 돌려주면 지금처럼 감사 + 다시 그리기이고 본인 답은 없다."""

    state: str | None = None
    reply: str = ""


# 「바뀐 것 없음」 — 다시 그리지 않고 본인 답도 없다.
UNCHANGED = CardResult()


def as_result(value: str | CardResult | None) -> CardResult:
    """`handle` 의 반환값을 결과로 — 문자열은 `CardResult(state=<문자열>)`."""
    return value if isinstance(value, CardResult) else CardResult(state=value)


def is_unchanged(value: object) -> bool:
    """「바뀐 것 없음」을 **명시했나** — `CardResult` 이고 `state` 가 `None` 일 때만.

    옛 처리기가 흘리는 `None` 반환은 여기 들지 않는다(늘 그랬듯 다시 그린다)."""
    return isinstance(value, CardResult) and value.state is None


@dataclass(frozen=True, slots=True)
class CardKind:
    name: str
    prefix: str
    handle: Callable[[CardAction], str | CardResult]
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
    handle: Callable[[CardAction], str | CardResult],
    render: Callable[[Tenant, str], CardView],
) -> CardKind:
    """카드 종류를 등록한다. `handle` 은 DB 만 쓴다 — 처리기·감사·다시 그리기 줄 쌓기가 한
    트랜잭션이라 재시도가 DB 효과·Outbox 줄을 두 번 내지 않는다. 외부 효과(Slack·HTTP)는 같은
    트랜잭션에서 Outbox 줄로 쌓거나 멱등이어야 한다(롤백이 되돌리지 못한다)."""
    kind = CardKind(name, prefix, handle, render)
    CARD_KINDS.register(name, kind)
    return kind


def kind_for_prefix(prefix: str) -> CardKind | None:
    for kind in CARD_KINDS.all().values():
        if kind.prefix == prefix:
            return kind
    return None
