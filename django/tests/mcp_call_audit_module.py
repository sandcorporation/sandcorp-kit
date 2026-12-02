"""모듈 자체가 `begin`·`finish` 를 가진 `CALL_AUDIT`(함수 두 개를 모듈에 둔 앱)."""

from __future__ import annotations

from collections.abc import Mapping

from sandcorp_kit.mcp.registry import Tool, ToolContext

CALLS: list[str] = []


def begin(entry: Tool, context: ToolContext, arguments: Mapping[str, object], stage: str) -> str:
    CALLS.append(f"begin:{entry.name}:{stage}")
    return entry.name


def finish(handle: object | None, context: ToolContext, outcome: str, code: str | None) -> None:
    CALLS.append(f"finish:{handle}:{outcome}")
