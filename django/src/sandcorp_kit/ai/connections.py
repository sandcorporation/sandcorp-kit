"""연결 목록(`GET /kit/ai/connections`) — MCP 연결·외부 어댑터 상태와 권한 범위.

- `mcp`: 이 테넌트에 동의가 살아 있는 OAuth 클라이언트마다(스코프 = 동의 스코프 합, 사용자 수).
- `notify`: 알림 채널마다 어댑터(클래스 이름, 시험용 Fake 인가).
- `ai`: 제공자(경로가 부르는 이름)마다 용도·모델, 상태는 Slot `ai.provider` 유효 바인딩의
  `Adapter.fake`.
비밀(클라이언트 비밀 해시·API 키)은 싣지 않는다.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import TypedDict, cast

from django.apps import apps

from sandcorp_kit.ai.budget import ai_settings
from sandcorp_kit.ai.labels import label, ro
from sandcorp_kit.core.context import current_tenant


class Connection(TypedDict):
    kind: str
    name: str
    status: str
    scopes: list[str]
    detail: dict[str, object]


class ShownConnection(Connection):
    label: str
    kind_label: str
    status_label: str
    abilities: list[str]


def _abilities(c: Connection, name: str) -> list[str]:
    """이 연결이 할 수 있는 일(권한 범위)을 사람 말로."""
    if c["kind"] == "notify":
        particle = ro(name)
        return [f"{name}{particle} 알림 보내기" if particle else f"알림 보내기 · {name}"]
    if c["kind"] == "ai":
        purposes = cast(list[str], c["detail"].get("purposes", []))
        return [f"{label(p)} 작성" for p in purposes]
    return [label(s) for s in c["scopes"]]


def shown(c: Connection) -> ShownConnection:
    prefix = {"notify": "channel", "ai": "provider"}.get(c["kind"], "")
    name = label(c["name"], prefix)
    return ShownConnection(
        **c,
        label=name,
        kind_label=label(c["kind"], "kind"),
        status_label=label(c["status"], "status"),
        abilities=_abilities(c, name),
    )


def _mcp() -> list[Connection]:
    if not apps.is_installed("sandcorp_kit.auth"):
        return []
    from sandcorp_kit.auth.models import Consent

    by_client: dict[int, Connection] = {}
    users: dict[int, set[int]] = {}
    consents = Consent.objects.filter(  # check_tenancy: allow — 문맥 테넌트로 거른다
        tenant=current_tenant(), revoked_at__isnull=True
    ).select_related("client")
    for consent in consents.order_by("client_id", "pk"):
        client = consent.client
        found = by_client.setdefault(
            client.pk,
            Connection(
                kind="mcp",
                name=client.name or client.client_id,
                status="active" if client.active else "disabled",
                scopes=[],
                detail={"client_id": client.client_id, "first_party": client.first_party},
            ),
        )
        found["scopes"] = sorted(set(found["scopes"]) | set(consent.scopes))
        users.setdefault(client.pk, set()).add(consent.user_id)
    for pk, found in by_client.items():
        found["detail"]["users"] = len(users[pk])
    return list(by_client.values())


def _notify() -> list[Connection]:
    if not apps.is_installed("sandcorp_kit.notify"):
        return []
    from sandcorp_kit.notify.slots import channel

    out: list[Connection] = []
    for kind in sorted(channel.keys or ()):
        # 어댑터를 만들지 않고 유효 바인딩만 읽는다(M0.1 「연결 응답」) — fake 는 `Adapter.fake`.
        binding = channel.describe(kind)
        out.append(
            Connection(
                kind="notify",
                name=kind,
                status="fake" if binding.fake else "configured",
                scopes=[],
                detail={"adapter": binding.adapter},
            )
        )
    return out


def _ai() -> list[Connection]:
    routes = cast(Mapping[str, Sequence[str]], ai_settings().get("ROUTES", {}))
    providers: dict[str, dict[str, set[str]]] = {}
    for purpose, names in routes.items():
        for name in names:
            provider, _, model = name.partition(":")
            slot = providers.setdefault(provider, {"purposes": set(), "models": set()})
            slot["purposes"].add(purpose)
            slot["models"].add(model)
    return [
        Connection(
            kind="ai",
            name=provider,
            status="fake" if _ai_fake(provider) else "configured",
            scopes=[],
            detail={"purposes": sorted(slot["purposes"]), "models": sorted(slot["models"])},
        )
        for provider, slot in sorted(providers.items())
    ]


def _ai_fake(name: str) -> bool:
    """어댑터를 만들지 않고 유효 바인딩만 읽는다(M0.1 「연결 응답」).

    모르는 이름은 점검(E001) 몫."""
    from sandcorp_kit.ai.slots import llm_provider
    from sandcorp_kit.core.ext import SlotMisconfigured

    try:
        return llm_provider.describe(name).fake
    except SlotMisconfigured:
        return False


def connections() -> list[ShownConnection]:
    return [shown(c) for c in (*_mcp(), *_notify(), *_ai())]
