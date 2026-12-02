"""호출 감사 대체 자리 `MCP["CALL_AUDIT"]`(spec/modules/mcp.md 「호출 감사 대체」).

앱이 자기 감사 표를 이미 가졌을 때 키트의 `mcp.tool.called` 감사 행(`protocol._audit`) 대신
`begin`·`finish` 한 쌍을 부르게 한다. 키트가 정하는 것은 부르는 때와 넘기는 값뿐이다.

- `begin(entry, context, arguments, stage)`: 도구를 찾은 직후, 스코프 검사보다 먼저.
  `arguments` 는 **원문이 아니다** — `AUDIT_ARGS` 제한을 거쳐 감사에 남겨도 되는 값만 담은 사본이다
  (제한 밖 값은 `{"len": n}`, `secret` 이름 값·`SecretStr` 은 `***`, 검사에 떨어진 호출은 모든 값
  `***`). 대체 구현이 와도 제한 밖 값 원문이 감사 쪽으로 가지 않게 하려는 것이다.
- `finish(handle, context, outcome, code)`: 스코프 거부를 포함한 모든 끝에서 한 번.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from collections.abc import Mapping

    from sandcorp_kit.mcp.registry import Tool, ToolContext

# `begin` 의 `stage` — 이 호출이 무엇인지.
STAGE_CALL = "call"  # 처리기를 실행한다(`confirm="app"` 도구와 확인 토큰을 실은 두 번째 호출 포함)
STAGE_PREVIEW = "preview"  # `confirm=True` 도구의 첫 호출 — 미리보기와 확인 토큰을 낸다
STAGE_PROPOSE = "propose"  # `approval="human"` 도구 — 실행하지 않고 승인 큐에 제안한다
STAGES = (STAGE_CALL, STAGE_PREVIEW, STAGE_PROPOSE)


class CallAudit(Protocol):
    def begin(
        self, entry: Tool, context: ToolContext, arguments: Mapping[str, object], stage: str
    ) -> object | None:
        """기록을 시작하고 핸들을 돌려준다. `None` 이면 기록을 생략(읽기 도구 등)하되 `finish` 는
        그래도 불린다. 예외를 던지면 도구를 실행하지 않고 JSON-RPC `-32603`."""
        ...

    def finish(
        self, handle: object | None, context: ToolContext, outcome: str, code: str | None
    ) -> None:
        """기록을 닫는다. `outcome` 은 감사 행의 `outcome` 과 같은 값(`ok`·`invalid_args`·
        `tool_error`·`denied`·`confirm_issued`·`pending_approval`), `code` 는 오류 코드 또는
        `None`. 예외는 응답을 바꾸지 않는다(운영 알림, 키트 감사 행이 대신 남는다)."""
        ...
