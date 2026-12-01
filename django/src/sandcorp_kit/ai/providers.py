"""LLM 제공자 어댑터(spec/modules/ai.md 「LlmProvider」). HTTP 만 쓰고 SDK 는 없다.

- `anthropic` — Messages API(`POST /v1/messages`, 헤더 `x-api-key`·`anthropic-version`).
- `openai` — Chat Completions(`POST /v1/chat/completions`, `Authorization: Bearer`).
- `fake` — 외부 없이 결정적으로 답한다. 시험은 `FakeProvider.script(...)` 로 답을 정한다.

오류 분류: 응답이 왔으면 `ProviderError(answered=True, usage=…)`
(과금된 usage 가 있으면 그만큼 정산),
응답 없이 끊기면 `ProviderError(answered=False)`(최대 비용으로 정산). 거절은 오류가 아니라
`LlmResponse.refused=True`.
"""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Literal, Protocol, cast

from sandcorp_kit.core.conf import kit_settings
from sandcorp_kit.core.effects import guard_effect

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
    """제공자 호출 실패. `answered` 는 응답(HTTP 상태)이 왔는가."""

    def __init__(
        self, message: str, *, answered: bool, status: int = 0, usage: Usage | None = None
    ) -> None:
        super().__init__(message)
        self.answered = answered
        self.status = status
        self.usage = usage or Usage()


class LlmProvider(Protocol):
    def complete(self, request: LlmRequest) -> LlmResponse: ...


# ── HTTP ─────────────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class HttpResponse:
    status: int
    body: bytes


class Transport(Protocol):
    def __call__(
        self, method: str, url: str, headers: Mapping[str, str], body: bytes | None
    ) -> HttpResponse:
        """응답을 돌려준다. 연결 전 실패는 `ConnectionError`, 응답 대기 중 끊김은 `TimeoutError`."""


def urllib_transport(
    method: str, url: str, headers: Mapping[str, str], body: bytes | None
) -> HttpResponse:  # pragma: no cover — 실네트워크(L04)
    request = urllib.request.Request(url, data=body, headers=dict(headers), method=method)
    try:
        with urllib.request.urlopen(request, timeout=120) as response:
            return HttpResponse(response.status, response.read())
    except urllib.error.HTTPError as error:
        return HttpResponse(error.code, error.read())
    except urllib.error.URLError as error:
        raise ConnectionError(str(error.reason)) from error


def _post(
    transport: Transport, url: str, headers: Mapping[str, str], payload: dict[str, JSON]
) -> tuple[dict[str, JSON], int]:
    started = time.monotonic()  # check_clock: allow — 지연 측정(벽시계 아님)
    try:
        answer = transport("POST", url, headers, json.dumps(payload).encode())
    except (ConnectionError, TimeoutError, OSError) as error:
        raise ProviderError(f"연결 실패: {error}", answered=False) from error
    latency = int((time.monotonic() - started) * 1000)  # check_clock: allow — 지연 측정
    try:
        data = json.loads(answer.body or b"{}")
    except ValueError as error:
        raise ProviderError(
            f"응답 본문이 JSON 이 아니다(HTTP {answer.status})", answered=True, status=answer.status
        ) from error
    if not isinstance(data, dict):
        raise ProviderError("응답 본문 모양이 틀렸다", answered=True, status=answer.status)
    if answer.status >= 400:
        error_obj = data.get("error")
        detail = error_obj.get("message", "") if isinstance(error_obj, dict) else ""
        raise ProviderError(f"HTTP {answer.status}: {detail}", answered=True, status=answer.status)
    return data, latency


def _schema_instruction(schema: dict[str, JSON] | None) -> str:
    if schema is None:
        return ""
    return (
        "\n\n다음 JSON 스키마에 맞는 JSON 객체 하나만 답한다. 설명·코드 울타리 없이.\n"
        + json.dumps(schema, ensure_ascii=False)
    )


def parse_json_output(text: str) -> JSON:
    """JSON 출력 읽기. 코드 울타리(```)를 걷어 낸다. 못 읽으면 `ProviderError`(응답은 옴)."""
    body = text.strip()
    if body.startswith("```"):
        body = body.split("\n", 1)[1] if "\n" in body else ""
        body = body.rsplit("```", 1)[0]
    try:
        return cast(JSON, json.loads(body))
    except ValueError as error:
        raise ProviderError("JSON 출력을 읽지 못했다", answered=True) from error


def _int(value: JSON) -> int:
    return value if isinstance(value, int) else 0


def _conf(name: str) -> Mapping[str, str]:
    ai = cast(Mapping[str, object], kit_settings().get("AI", {}))
    providers = cast(Mapping[str, object], ai.get("PROVIDERS", {}))
    return cast(Mapping[str, str], providers.get(name, {}))


class AnthropicProvider:
    VERSION = "2023-06-01"

    def __init__(self, transport: Transport | None = None) -> None:
        self.transport = transport or urllib_transport

    def complete(self, request: LlmRequest) -> LlmResponse:
        guard_effect("제공자 complete")
        conf = _conf("anthropic")
        payload: dict[str, JSON] = {
            "model": request.model,
            "max_tokens": request.max_tokens,
            "system": request.system + _schema_instruction(request.response_schema),
            "messages": [{"role": m.role, "content": m.content} for m in request.messages],
        }
        if request.temperature is not None:
            payload["temperature"] = request.temperature
        if request.tools:
            payload["tools"] = [
                {"name": t.name, "description": t.description, "input_schema": t.input_schema}
                for t in request.tools
            ]
        headers = {
            "x-api-key": conf.get("API_KEY", ""),
            "anthropic-version": self.VERSION,
            "content-type": "application/json",
        }
        base = conf.get("BASE_URL", "https://api.anthropic.com")
        data, latency = _post(self.transport, f"{base}/v1/messages", headers, payload)
        raw_usage = data.get("usage")
        usage_obj = raw_usage if isinstance(raw_usage, dict) else {}
        usage = Usage(
            input=_int(usage_obj.get("input_tokens")),
            output=_int(usage_obj.get("output_tokens")),
            cached=_int(usage_obj.get("cache_read_input_tokens")),
        )
        texts: list[str] = []
        calls: list[ToolCall] = []
        content = data.get("content")
        for block in content if isinstance(content, list) else []:
            if not isinstance(block, dict):
                continue
            if block.get("type") == "text":
                texts.append(str(block.get("text", "")))
            elif block.get("type") == "tool_use":
                args = block.get("input")
                calls.append(
                    ToolCall(
                        str(block.get("id", "")),
                        str(block.get("name", "")),
                        args if isinstance(args, dict) else {},
                    )
                )
        return _finish(
            request,
            "".join(texts),
            usage,
            str(data.get("model", request.model)),
            latency,
            tuple(calls),
            refused=data.get("stop_reason") == "refusal",
        )


class OpenAIProvider:
    def __init__(self, transport: Transport | None = None) -> None:
        self.transport = transport or urllib_transport

    def complete(self, request: LlmRequest) -> LlmResponse:
        guard_effect("제공자 complete")
        conf = _conf("openai")
        messages: list[JSON] = [
            {
                "role": "system",
                "content": request.system + _schema_instruction(request.response_schema),
            }
        ]
        messages += [{"role": m.role, "content": m.content} for m in request.messages]
        payload: dict[str, JSON] = {
            "model": request.model,
            "messages": messages,
            "max_completion_tokens": request.max_tokens,
        }
        if request.temperature is not None:
            payload["temperature"] = request.temperature
        if request.tools:
            payload["tools"] = [
                {
                    "type": "function",
                    "function": {
                        "name": t.name,
                        "description": t.description,
                        "parameters": t.input_schema,
                    },
                }
                for t in request.tools
            ]
        headers = {
            "Authorization": f"Bearer {conf.get('API_KEY', '')}",
            "Content-Type": "application/json",
        }
        base = conf.get("BASE_URL", "https://api.openai.com")
        data, latency = _post(self.transport, f"{base}/v1/chat/completions", headers, payload)
        raw_usage = data.get("usage")
        usage_obj = raw_usage if isinstance(raw_usage, dict) else {}
        details = usage_obj.get("prompt_tokens_details")
        cached = _int(details.get("cached_tokens")) if isinstance(details, dict) else 0
        usage = Usage(
            input=max(_int(usage_obj.get("prompt_tokens")) - cached, 0),
            output=_int(usage_obj.get("completion_tokens")),
            cached=cached,
        )
        choices = data.get("choices")
        first = choices[0] if isinstance(choices, list) and choices else {}
        message = first.get("message") if isinstance(first, dict) else None
        message = message if isinstance(message, dict) else {}
        calls: list[ToolCall] = []
        raw_calls = message.get("tool_calls")
        for call in raw_calls if isinstance(raw_calls, list) else []:
            function = call.get("function") if isinstance(call, dict) else None
            if not isinstance(call, dict) or not isinstance(function, dict):
                continue
            try:
                args = json.loads(str(function.get("arguments") or "{}"))
            except ValueError:
                args = {}
            calls.append(
                ToolCall(
                    str(call.get("id", "")),
                    str(function.get("name", "")),
                    args if isinstance(args, dict) else {},
                )
            )
        refusal = message.get("refusal")
        return _finish(
            request,
            str(message.get("content") or ""),
            usage,
            str(data.get("model", request.model)),
            latency,
            tuple(calls),
            refused=bool(refusal),
        )


def _finish(
    request: LlmRequest,
    text: str,
    usage: Usage,
    model: str,
    latency: int,
    calls: tuple[ToolCall, ...],
    *,
    refused: bool,
) -> LlmResponse:
    parsed: JSON = None
    if request.response_schema is not None and not refused and not calls:
        try:
            parsed = parse_json_output(text)
        except ProviderError as error:
            raise ProviderError(str(error), answered=True, usage=usage) from error
    return LlmResponse(text, usage, model, latency, parsed, calls, refused)


# ── fake ─────────────────────────────────────────────────────────────

FakeStep = LlmResponse | ProviderError | Callable[[LlmRequest], LlmResponse]


@dataclass
class FakeProvider:
    """외부 없는 제공자. 정한 답(`script`)이 없으면 입력 앞부분을 되돌리는 결정적 답을 준다.

    usage 는 글자 수로 센다(입력 = 시스템 + 메시지 글자 수, 출력 = 답 글자 수).
    """

    steps: list[FakeStep] = field(default_factory=list)
    requests: list[LlmRequest] = field(default_factory=list)

    def script(self, *steps: FakeStep) -> FakeProvider:
        self.steps.extend(steps)
        return self

    def complete(self, request: LlmRequest) -> LlmResponse:
        guard_effect("제공자 complete")
        self.requests.append(request)
        if self.steps:
            step = self.steps.pop(0)
            if isinstance(step, ProviderError):
                raise step
            return step if isinstance(step, LlmResponse) else step(request)
        prompt = request.system + "".join(m.content for m in request.messages)
        last = request.messages[-1].content if request.messages else ""
        # 줄은 「 · 」로 잇는다 — 「수강생: 가 수업: 나」처럼 두 값이 붙어 보이지 않게.
        lines = (" ".join(line.split()) for line in last.splitlines())
        text = " · ".join(line for line in lines if line)[:120]
        if request.response_schema is not None:
            text = json.dumps({"summary": text}, ensure_ascii=False)
        text = text[: request.max_tokens]
        return _finish(
            request,
            text,
            Usage(input=len(prompt), output=len(text)),
            request.model,
            0,
            (),
            refused=False,
        )


_override: dict[str, LlmProvider] = {}
_default: dict[str, LlmProvider] = {}


def provider(name: str) -> LlmProvider:
    """이름(`anthropic`·`openai`·`fake`)으로 제공자를 얻는다. 시험은 `use_provider` 로 바꾼다."""
    guard_effect("provider")
    if name in _override:
        return _override[name]
    if name not in _default:
        factories: dict[str, Callable[[], LlmProvider]] = {
            "anthropic": AnthropicProvider,
            "openai": OpenAIProvider,
            "fake": FakeProvider,
        }
        if name not in factories:
            raise KeyError(name)
        _default[name] = factories[name]()
    return _default[name]


@contextmanager
def use_provider[P: LlmProvider](name: str, value: P) -> Iterator[P]:
    before = _override.get(name)
    _override[name] = value
    try:
        yield value
    finally:
        if before is None:
            _override.pop(name, None)
        else:
            _override[name] = before
