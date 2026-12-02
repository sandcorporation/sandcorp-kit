"""데모 MCP 호출 감사 대체 — 학원 앱이 자기 감사 장부에 도구 호출을 남긴다(`MCP["CALL_AUDIT"]`).

`begin` 이 장부 줄을 열고 `finish` 가 닫는다. 읽기 도구는 `begin` 이 `None` 을 돌려 줄을 만들지
않는다(그래도 `finish` 는 불린다). 키트가 넘기는 인자는 `AUDIT_ARGS` 제한을 거친 사본이라 메모·답장
본문 원문이 장부로 가지 않는다. 장부는 데모라 메모리 목록이다(앱은 자기 표에 쓴다).
"""

from collections.abc import Mapping

from sandcorp_kit.mcp.registry import Tool, ToolContext

LEDGER: list[dict[str, object]] = []


def begin(
    entry: Tool, context: ToolContext, arguments: Mapping[str, object], stage: str
) -> dict[str, object] | None:
    if entry.read_only:
        return None
    line: dict[str, object] = {
        "tool": entry.name,
        "stage": stage,
        "actor": context.principal.user_id,
        "args": dict(arguments),
    }
    LEDGER.append(line)
    return line


def finish(
    handle: dict[str, object] | None, context: ToolContext, outcome: str, code: str | None
) -> None:
    if handle is not None:
        handle["outcome"] = outcome
        handle["error"] = code
