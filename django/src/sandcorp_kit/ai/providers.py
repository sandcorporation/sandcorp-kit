"""LLM 제공자 어댑터(spec/modules/ai.md 「LlmProvider」). HTTP 만 쓰고 SDK 는 없다.

호출은 관문(`core.outbound`) `configured` 전송기로만 한다(core.md 「안전한 외부 HTTP」) —
어댑터는 Slot `ai.provider`(`ai/slots.py`) 뒤에 있다 — 해석은 `llm_provider.resolve(이름)`, 시험은
`llm_provider.override({이름: 인스턴스})`. 생성자 `(options, *, account, transport=None)` —
설정을 스스로 읽지 않고, `transport` 가 없으면 계정 옵션으로 만든다.

- `anthropic` — Messages API(`POST /v1/messages`, 헤더 `x-api-key`·`anthropic-version`). 계정 옵션
  `FEDERATION` 이면 키 대신 workload identity federation 액세스 토큰(`ai/federation.py`)을
  `authorization: Bearer` 로 싣고, 401 이면 캐시를 버려 한 번만 다시 교환·재전송한다.
- `openai` — Chat Completions(`POST /v1/chat/completions`, `Authorization: Bearer`).
- `fake` — 외부 없이 결정적으로 답한다. 시험은 `FakeProvider.script(...)` 로 답을 정한다.

오류 분류: 응답이 왔으면 `ProviderError(answered=True, usage=…)`
(과금된 usage 가 있으면 그만큼 정산),
응답 없이 끊기면 `ProviderError(answered=False)`(최대 비용으로 정산) — 요청을 보낸 뒤
응답을 잃었으면 `uncertain=True`(대체 모델로 넘어가지 않는다, C10). 거절은 오류가 아니라
`LlmResponse.refused=True`.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable, Mapping, Sequence
from typing import ClassVar, cast

from sandcorp_kit.ai.federation import FederationSession, parse_config
from sandcorp_kit.ai.llm import (
    JSON,
    LlmProvider,
    LlmRequest,
    LlmResponse,
    Message,
    ProviderError,
    Role,
    ToolCall,
    ToolSpec,
    Usage,
)
from sandcorp_kit.core.effects import guard_effect
from sandcorp_kit.core.errors import KitConfigError
from sandcorp_kit.core.ext import AccountRef, Adapter, Health, HealthStatus, status_health
from sandcorp_kit.core.outbound import (
    Header,
    Limits,
    Network,
    OutboundFailed,
    OutboundRefused,
    Reply,
    Signer,
    Target,
    Transmitter,
    configured,
    parse,
)
from sandcorp_kit.core.outbound.address import Url

__all__ = [  # 형식은 `ai.llm` 에 있고 여기서도 그대로 쓴다
    "JSON",
    "AnthropicProvider",
    "FakeProvider",
    "LlmProvider",
    "LlmRequest",
    "LlmResponse",
    "Message",
    "OpenAIProvider",
    "ProviderError",
    "Role",
    "ToolCall",
    "ToolSpec",
    "Usage",
]

# ── HTTP(관문) ───────────────────────────────────────────────────────


def _base(options: Mapping[str, object], default_base: str) -> str:
    return str(options.get("BASE_URL") or default_base).rstrip("/")


def _endpoint(options: Mapping[str, object], default_base: str, path: str) -> Url:
    """`BASE_URL`(없으면 기본) + 끝점 경로. 주소 문법이 틀리면 `OutboundRefused`."""
    return parse(_base(options, default_base) + path)


def _authorized(
    session: FederationSession | None, limits: Limits, call: Callable[[], Reply]
) -> Reply:
    """`call` 하나. federation 이면 먼저 토큰을 얻고(교환은 캐시 밖일 때만), 401 이면 캐시를 버려
    한 번만 다시 교환해 한 번만 다시 부른다 — 401 은 처리 전 거부라 재전송이 안전하다(그 밖
    상태는 다시 보내지 않는다). 교환 실패는 `ProviderError(answered=False)`."""
    if session is None:
        return call()
    session.token(limits=limits)
    reply = call()
    if reply.status == 401:
        session.invalidate()
        session.token(limits=limits)
        reply = call()
    return reply


def _post(
    transmitter: Callable[[], Transmitter],
    url: str,
    headers: Mapping[str, str],
    payload: dict[str, JSON],
    session: FederationSession | None = None,
) -> tuple[dict[str, JSON], int]:
    """관문으로 POST 하나. 거부·요청 전 실패(`effect=none`) → `ProviderError(answered=False)`,
    요청 바이트를 쓴 뒤 응답을 잃음(`effect=possible`) → 거기에 `uncertain=True`(C10)."""
    started = time.monotonic()  # check_clock: allow — 지연 측정(벽시계 아님)
    body = json.dumps(payload).encode()
    try:
        answer = _authorized(
            session,
            Limits.API,
            lambda: transmitter().fetch(url, method="POST", headers=headers, body=body),
        )
    except OutboundRefused as error:
        raise ProviderError(f"관문 거부: {error.reason}", answered=False) from error
    except OutboundFailed as error:
        raise ProviderError(
            f"연결 실패: {error.stage}/{error.reason}",
            answered=False,
            uncertain=error.effect == "possible",
        ) from error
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


class _HttpProvider(Adapter):
    """계정 옵션(`ADAPTERS["ai.provider"][<이름>][<별칭>]["OPTIONS"]`) → 관문 `configured` 전송기
    (`LLM` 한도, 키는 끝점에만). health 는 `HEALTH_PATH` 의 GET 하나(과금 없는 모델 목록)."""

    NAME: ClassVar[str]
    DEFAULT_BASE: ClassVar[str]
    PATH: ClassVar[str]
    HEALTH_PATH: ClassVar[str] = "/v1/models"
    fake: ClassVar[bool] = False

    def __init__(
        self,
        options: Mapping[str, object],
        *,
        account: AccountRef,
        transport: Transmitter | None = None,
    ) -> None:
        super().__init__(options, account=account)
        self.transport = transport
        self.health_transport: Transmitter | None = None  # 시험이 가짜 네트워크 전송기를 건다
        self.network: Network | None = None  # 시험이 가짜 네트워크를 건다(전송기·교환·신원 발급)
        self._federation: FederationSession | None = None

    @classmethod
    def credential(cls, key: str, target: Target) -> Header:
        raise NotImplementedError

    @classmethod
    def _credential(
        cls, options: Mapping[str, object], target: Target, session: FederationSession | None
    ) -> Signer | Header:
        """끝점에만 싣는 자격 — federation 이면 보낼 때마다 캐시의 토큰으로 `authorization`."""
        if session is not None:
            return session.signer(target)
        return cls.credential(str(options.get("API_KEY") or ""), target)

    @classmethod
    def transmitter(
        cls,
        options: Mapping[str, object],
        *,
        network: Network | None = None,
        session: FederationSession | None = None,
    ) -> Transmitter:
        """계정 옵션으로 만든 전송기. 출처는 `BASE_URL` 의 출처 하나, 비밀은 끝점 POST 에만."""
        url = _endpoint(options, cls.DEFAULT_BASE, cls.PATH)
        target = Target(url.origin, "POST", url.path)
        return configured(
            f"ai.provider/{cls.NAME}",
            origins=[url.origin],
            limits=Limits.LLM,
            credentials=[cls._credential(options, target, session)],
            network=network,
        )

    @classmethod
    def health_transmitter(
        cls,
        options: Mapping[str, object],
        *,
        network: Network | None = None,
        session: FederationSession | None = None,
    ) -> Transmitter:
        """health 전용 — `HEALTH` 한도(3초), 키는 모델 목록 GET 에만."""
        url = _endpoint(options, cls.DEFAULT_BASE, cls.HEALTH_PATH)
        target = Target(url.origin, "GET", url.path)
        return configured(
            f"ai.provider/{cls.NAME}/health",
            origins=[url.origin],
            limits=Limits.HEALTH,
            credentials=[cls._credential(options, target, session)],
            network=network,
        )

    def _session(self) -> FederationSession | None:
        """federation 계정이면 그 세션(캐시는 계정별). 이 어댑터는 키만 쓴다."""
        return None

    def health_headers(self) -> dict[str, str]:
        return {}

    def health(self) -> Health:
        """모델 목록 GET 하나 — 2xx `ok`, 429 `degraded`, 그 밖·실패 `down`. 본문은 읽지 않는다."""
        url = _base(self.options, self.DEFAULT_BASE) + self.HEALTH_PATH
        try:
            session = self._session()
            sender = self.health_transport or self.health_transmitter(
                self.options, network=self.network, session=session
            )
            answer = _authorized(
                session,
                Limits.HEALTH,
                lambda: sender.fetch(url, headers=self.health_headers()),
            )
        except KitConfigError as error:
            return Health(HealthStatus.DOWN, str(error))
        except ProviderError as error:
            return Health(HealthStatus.DOWN, str(error))
        except OutboundRefused as error:
            return Health(HealthStatus.DOWN, f"관문 거부: {error.reason}")
        except OutboundFailed as error:
            return Health(HealthStatus.DOWN, f"{error.stage}/{error.reason}")
        return status_health(answer.status)

    def _transmitter(self) -> Transmitter:
        if self.transport is None:
            self.transport = self.transmitter(
                self.options, network=self.network, session=self._session()
            )
        return self.transport

    def _url(self) -> str:
        return _base(self.options, self.DEFAULT_BASE) + self.PATH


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


class AnthropicProvider(_HttpProvider):
    """health: `GET /v1/models`(Models API — 모델 목록, 과금 없음, 같은 키·버전 머리)."""

    NAME = "anthropic"
    name: ClassVar[str] = "anthropic"
    DEFAULT_BASE = "https://api.anthropic.com"
    PATH = "/v1/messages"
    VERSION = "2023-06-01"

    @classmethod
    def credential(cls, key: str, target: Target) -> Header:
        return Header("x-api-key", key, to=target)

    def _session(self) -> FederationSession | None:
        if self._federation is None:
            config = parse_config(self.options)  # 틀리면 KitConfigError(시작 검사 kit_ai.E004)
            if config is None:
                return None
            self._federation = FederationSession(
                config,
                base_url=_base(self.options, self.DEFAULT_BASE),
                account=self.account,
                network=self.network,
            )
        return self._federation

    def health_headers(self) -> dict[str, str]:
        return {"anthropic-version": self.VERSION}

    def complete(self, request: LlmRequest) -> LlmResponse:
        guard_effect("제공자 complete")
        payload: dict[str, JSON] = {
            "model": request.model,
            "max_tokens": request.max_tokens,
            "system": request.system + _schema_instruction(request.response_schema),
            "messages": [{"role": m.role, "content": m.content} for m in request.messages],
        }
        # 생각을 늘 명시한다 — 켜진 모델은 생각 토큰이 `max_tokens` 를 먹는다(호출 쪽이 끌 수 있다)
        payload["thinking"] = {"type": "disabled" if request.thinking == "off" else "adaptive"}
        if request.effort is not None:
            payload["output_config"] = {"effort": request.effort}
        if request.temperature is not None:
            payload["temperature"] = request.temperature
        if request.tools:
            payload["tools"] = [
                {"name": t.name, "description": t.description, "input_schema": t.input_schema}
                for t in request.tools
            ]
        headers = {"anthropic-version": self.VERSION, "content-type": "application/json"}
        data, latency = _post(self._transmitter, self._url(), headers, payload, self._session())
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
            stop_reason=str(data.get("stop_reason") or ""),
        )


class OpenAIProvider(_HttpProvider):
    """health: `GET /v1/models`(Models API — 모델 목록, 과금 없음, `Authorization: Bearer`)."""

    NAME = "openai"
    name: ClassVar[str] = "openai"
    DEFAULT_BASE = "https://api.openai.com"
    PATH = "/v1/chat/completions"

    @classmethod
    def credential(cls, key: str, target: Target) -> Header:
        return Header("Authorization", f"Bearer {key}", to=target)

    def complete(self, request: LlmRequest) -> LlmResponse:
        guard_effect("제공자 complete")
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
        headers = {"Content-Type": "application/json"}
        data, latency = _post(self._transmitter, self._url(), headers, payload)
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
    stop_reason: str = "",
) -> LlmResponse:
    parsed: JSON = None
    if request.response_schema is not None and not refused and not calls:
        if stop_reason == "max_tokens":  # 잘린 JSON 은 읽지 않는다 — 「못 읽음」과 구분한다
            raise ProviderError(
                "답이 출력 한도(max_tokens)에서 잘렸다", answered=True, usage=usage, truncated=True
            )
        try:
            parsed = parse_json_output(text)
        except ProviderError as error:
            raise ProviderError(str(error), answered=True, usage=usage) from error
    return LlmResponse(text, usage, model, latency, parsed, calls, refused, stop_reason)


# ── fake ─────────────────────────────────────────────────────────────

FakeStep = LlmResponse | ProviderError | Callable[[LlmRequest], LlmResponse]


FAKE_ACCOUNT = AccountRef("ai.provider", "fake", "default", "default")


class FakeProvider(Adapter):
    """외부 없는 제공자. 정한 답(`script`)이 없으면 입력 앞부분을 되돌리는 결정적 답을 준다.

    usage 는 글자 수로 센다(입력 = 시스템 + 메시지 글자 수, 출력 = 답 글자 수). 시험은
    `FakeProvider().script(...)` 처럼 옵션 없이 만들어 `llm_provider.override` 로 넣는다.
    """

    name: ClassVar[str] = "fake"
    fake: ClassVar[bool] = True

    def __init__(
        self,
        options: Mapping[str, object] | None = None,
        *,
        account: AccountRef = FAKE_ACCOUNT,
        steps: Sequence[FakeStep] = (),
    ) -> None:
        super().__init__(options or {}, account=account)
        self.steps: list[FakeStep] = list(steps)
        self.requests: list[LlmRequest] = []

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
