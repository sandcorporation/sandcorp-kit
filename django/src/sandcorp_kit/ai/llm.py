"""LLM 제공자 인터페이스(spec/modules/ai.md 「LlmProvider」) — 어댑터 없이 형식만.

`ai/slots.py` 가 이것만 import 한다(어댑터 모듈 `providers` 는 이름표 점 경로로만).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal, Protocol

type JSON = bool | int | float | str | list[JSON] | dict[str, JSON] | None
Role = Literal["user", "assistant"]


@dataclass(frozen=True, slots=True)
class Message:
    role: Role
    content: str


@dataclass(frozen=True, slots=True)
class ToolSpec:
    name: str
    description: str
    input_schema: dict[str, JSON]


@dataclass(frozen=True, slots=True)
class LlmRequest:
    model: str
    system: str
    messages: Sequence[Message]
    max_tokens: int
    temperature: float | None = None
    tools: Sequence[ToolSpec] = ()
    # JSON 출력 — 어댑터는 스키마를 시스템 지시에 덧붙이고 답을 JSON 으로 읽는다.
    response_schema: dict[str, JSON] | None = None


@dataclass(frozen=True, slots=True)
class Usage:
    """토큰 수. `input` 은 캐시에서 읽지 않은 입력, `cached` 는 캐시에서 읽은 입력."""

    input: int = 0
    output: int = 0
    cached: int = 0

    def as_json(self) -> dict[str, int]:
        return {"in": self.input, "out": self.output, "cached": self.cached}


@dataclass(frozen=True, slots=True)
class ToolCall:
    id: str
    name: str
    input: dict[str, JSON]


@dataclass(frozen=True, slots=True)
class LlmResponse:
    text: str
    usage: Usage
    model: str
    latency_ms: int = 0
    json: JSON = None
    tool_calls: tuple[ToolCall, ...] = ()
    refused: bool = False


class ProviderError(Exception):
    """제공자 호출 실패. `answered` 는 응답(HTTP 상태)이 왔는가, `uncertain` 은 요청 바이트를
    쓴 뒤 응답을 잃었는가(관문 `effect=possible` — 과금됐을 수 있어 대체 모델로 넘어가지 않는다)."""

    def __init__(
        self,
        message: str,
        *,
        answered: bool,
        status: int = 0,
        usage: Usage | None = None,
        uncertain: bool = False,
    ) -> None:
        super().__init__(message)
        self.answered = answered
        self.uncertain = uncertain
        self.status = status
        self.usage = usage or Usage()


class LlmProvider(Protocol):
    def complete(self, request: LlmRequest) -> LlmResponse: ...
