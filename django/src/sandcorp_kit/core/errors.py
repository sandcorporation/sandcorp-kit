"""오류 형식과 오류 갈래(spec/modules/core.md 「오류 형식」·「오류 계약표」).

본문은 언제나 `{"error": "<code>", "message": "<사람용>", "fields": {"<필드>": ["<code>"]}}` 이고,
오류에 따라 키를 더한다(예: 501 `feature_unavailable` 의 `module`).

호출자에게 답하는 키트 오류는 갈래 여섯(`Rejected`·`NotFound`·`Conflict`·`NotPermitted`·
`NeedsHuman`·`Transient`) 중 하나에 속한다. 갈래를 읽어 동작을 고르는 것은 이 모듈의 변환
함수(`as_kit_error`·`http_answer`·`tool_result`·`worker_outcome`·`cli_exit`)뿐이다.
배포 설정이 틀린 것은 갈래 밖 `KitConfigError` 다.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, ClassVar, Literal

from django.core.exceptions import ImproperlyConfigured, ValidationError
from django.core.exceptions import PermissionDenied as _DjangoPermissionDenied  # noqa: TID251 — 변환 자리
from django.core.management import CommandError
from django.dispatch import Signal
from django.http import Http404, JsonResponse  # noqa: TID251 — 변환 자리

from sandcorp_kit.core.signals import kit_error_answered, kit_ops_alert, kit_worker_denied

if TYPE_CHECKING:
    from django.http import HttpRequest

FieldErrors = Mapping[str, Sequence[str]]
ops_log = logging.getLogger("sandcorp_kit.ops")


class KitError(Exception):
    """오류 형식으로 답할 수 있는 키트 오류. `process_exception` 이 응답으로 바꾼다."""

    code = "error"
    status = 400
    # 참이면 이 오류로 끝난 요청을 보안 기록(`SecurityEvent`, 감사 모듈)에 남긴다.
    security: ClassVar[bool] = False
    # MCP 도구 호출 감사의 결과(`tool_error`·`denied`). 갈래가 아니라 클래스가 정한다.
    audit: ClassVar[str] = "tool_error"

    def __init__(
        self,
        message: str = "",
        *,
        code: str | None = None,
        fields: FieldErrors | None = None,
        extra: Mapping[str, str] | None = None,
    ) -> None:
        super().__init__(message)
        if code is not None:  # 동적 code — 계약표에 선언한 것만(계약 대조 시험)
            self.code = code
        self.fields: dict[str, list[str]] = {k: list(v) for k, v in (fields or {}).items()}
        self.extra: dict[str, str] = dict(extra or {})

    def headers(self) -> dict[str, str]:
        """응답에 더할 머리(`WWW-Authenticate`·`Retry-After`). 기본은 없음."""
        return {}

    def response(self, message: str | None = None) -> JsonResponse:
        """오류 형식 응답. `message` 를 주면 예외 문장 대신 그것을 싣는다."""
        shown = str(self) if message is None else message
        response = error_response(
            self.code, shown, self.status, fields=self.fields, extra=self.extra
        )
        for name, value in self.headers().items():
            response[name] = value
        return response


def error_body(
    code: str,
    message: str,
    *,
    fields: FieldErrors | None = None,
    extra: Mapping[str, str] | None = None,
) -> dict[str, object]:
    body: dict[str, object] = {
        "error": code,
        "message": message,
        "fields": {k: list(v) for k, v in (fields or {}).items()},
    }
    for key, value in (extra or {}).items():
        if key in body:
            raise ValueError(f"오류 형식의 고정 키는 덮어쓸 수 없다: {key}")
        body[key] = value
    return body


def error_response(
    code: str,
    message: str,
    status: int,
    *,
    fields: FieldErrors | None = None,
    extra: Mapping[str, str] | None = None,
) -> JsonResponse:
    return JsonResponse(
        error_body(code, message, fields=fields, extra=extra),
        status=status,
        json_dumps_params={"ensure_ascii": False},
    )


# --- 갈래(spec/modules/core.md 「오류 계약표」) ---
class Rejected(KitError):
    """갈래 — 입력·업무 규칙 위반. 같은 입력으로 다시 해도 같다. 하위: 400·413·422·429·501."""

    code = "rejected"
    status = 400

    @classmethod
    def at(cls, field: str, code: str, message: str) -> Rejected:
        """칸 하나의 거부 — `fields={field: [code]}`, `code` 도 같은 값."""
        return cls(message, code=code, fields={field: [code]})


class NotFound(KitError):
    """갈래 — 없는 대상. 다른 테넌트의 행도 이것이다(존재를 드러내지 않는다)."""

    code = "not_found"
    status = 404


class Conflict(KitError):
    """갈래 — 지금 상태로는 못 한다(전이 불가·남이 먼저 바꿈·이미 함).

    다시 읽고 판단하면 달라질 수 있다.
    """

    code = "conflict"
    status = 409


class NotPermitted(KitError):
    """갈래 — 인증·권한·테넌트 경계 거부. 하위: 400·401·403·429, `security`, `headers()`."""

    code = "forbidden"
    status = 403
    audit: ClassVar[str] = "denied"

    def __init_subclass__(cls, **kwargs: object) -> None:
        # MCP 감사 `denied` 는 갈래가 아니라 클래스가 정한다 — 선언하지 않은 하위는 지금처럼
        # `tool_error`(호환 벡터 `core/compat/errors/mcp-tool.json`).
        super().__init_subclass__(**kwargs)
        if "audit" not in vars(cls):
            cls.audit = "tool_error"


class NeedsHuman(KitError):
    """갈래 — 자동으로 더 갈 수 없다(결과를 모름·운영자 확인). 실패로 세지 않는다."""

    code = "needs_human"
    status = 500


class Transient(KitError):
    """갈래 — 일시 장애. 시간이 지나면 될 수 있다. `retry_after` 가 있으면 `Retry-After`(C4)."""

    code = "unavailable"
    status = 503

    def __init__(
        self,
        message: str = "",
        *,
        code: str | None = None,
        fields: FieldErrors | None = None,
        extra: Mapping[str, str] | None = None,
        retry_after: int | None = None,
    ) -> None:
        super().__init__(message, code=code, fields=fields, extra=extra)
        self.retry_after = retry_after

    def headers(self) -> dict[str, str]:
        return {} if self.retry_after is None else {"Retry-After": str(self.retry_after)}


# --- 지금 오류(spec/modules/core.md 「오류 계약표」 — 갈래에 놓는 표) ---


class Unauthenticated(NotPermitted):
    code = "unauthenticated"
    status = 401


class InsufficientScope(NotPermitted):
    """주체에게 그 동작의 스코프가 없다. 보안 기록에 남는다. MCP 감사는 `denied`."""

    code = "insufficient_scope"
    status = 403
    security = True
    audit: ClassVar[str] = "denied"
    # 문장을 키트가 이 스코프 이름으로 지었을 때만(`audit.security.deny`). 응답할 때 이름을
    # 요청의 토큰 발급자 쪽 이름으로 바꾼다(`register_scope_namer`).
    scope: str = ""

    @staticmethod
    def sentence(name: str | None) -> str:
        return "스코프가 없다" if name is None else f"{name} 스코프가 없다"


class InvalidArgs(Rejected):
    code = "invalid_args"
    status = 400


class InvalidFilter(Rejected):
    """목록 쿼리가 허용 목록 밖이거나 읽을 수 없는 필드를 썼거나 값이 틀렸다."""

    code = "invalid_filter"
    status = 400


class InvalidCursor(Rejected):
    """keyset `cursor` 가 위조됐거나 다른 목록 쿼리의 것이다."""

    code = "invalid_cursor"
    status = 400


class FeatureUnavailable(Rejected):
    """선택 모듈이 없어 못 하는 기능. 본문에 `module` 을 더한다."""

    code = "feature_unavailable"
    status = 501

    def __init__(self, module: str, message: str = "") -> None:
        super().__init__(message or f"{module} 모듈이 설치되지 않았다", extra={"module": module})


class TenantError(Exception):
    """테넌트 문맥 오류의 표지(갈래 아님). 하위는 갈래 하나와 이 표지를 함께 상속한다 —
    `TenantMiddleware` 가 자체 거부로 답하고, 감사가 보안 기록 action 을 `tenant.resolve` 로
    고른다."""

    code: str  # 하위의 갈래가 정한다 — 표지로 잡아도 code 를 읽을 수 있다


class NoTenantContext(Rejected, TenantError):
    """다중 테넌트에서 문맥 없이 테넌트 행을 읽거나 쓰려 했다."""

    code = "tenant_required"
    status = 400


class CrossTenantReference(Rejected, TenantError):
    """다른 테넌트의 행을 가리키는 FK·테넌트 값을 쓰려 했다."""

    code = "cross_tenant_reference"
    status = 400


class TenantMismatch(NotPermitted, TenantError):
    """테넌트 후보(토큰·헤더·서브도메인)가 서로 다르다."""

    code = "tenant_mismatch"
    status = 400
    security = True


class TenantForbidden(NotPermitted, TenantError):
    """없는·정지된 테넌트이거나 세션 사용자의 활성 멤버십이 없다."""

    code = "tenant_forbidden"
    status = 403
    security = True


BRANCHES: tuple[type[KitError], ...] = (
    Rejected,
    NotFound,
    Conflict,
    NotPermitted,
    NeedsHuman,
    Transient,
)


def branch_of(error: KitError | type[KitError]) -> type[KitError] | None:
    """오류가 속한 갈래. 갈래 밖(아직 옮기지 않은 클래스)이면 None."""
    cls = error if isinstance(error, type) else type(error)
    found = [branch for branch in BRANCHES if issubclass(cls, branch)]
    return found[0] if len(found) == 1 else None


class KitConfigError(ImproperlyConfigured):
    """갈래 밖 — 배포 설정·선언이 틀렸다. 고칠 사람은 배포자다(호출자 응답 계약에 없다).

    공개 경계는 내용을 지우고(`internal_error`) 운영 로그·알림에 원래 클래스·메시지를 남긴다.
    """


def is_config_error(exc: BaseException) -> bool:
    """설정 오류인가 — `KitConfigError` 와 Django `ImproperlyConfigured`."""
    return isinstance(exc, ImproperlyConfigured)


def config_failure(boundary: str, exc: ImproperlyConfigured) -> None:
    """설정 오류를 운영 로그(원래 클래스·메시지)에 남기고 운영 알림(`kit_ops_alert`)을 낸다.

    응답에는 내용을 싣지 않는다 — 공개 경계는 이것을 부르고 `internal_error` 만 답한다.
    """
    ops_log.error("설정 오류(%s) %s: %s", boundary, type(exc).__name__, exc, exc_info=exc)
    _robust(kit_ops_alert, sender=type(exc), boundary=boundary, error=exc)


def _robust(signal: Signal, **kwargs: object) -> None:
    """곁가지 신호는 `send_robust` 로 — 받는 쪽 예외는 운영 로그에만 남고 부른 쪽 길(상태 확정·
    응답)을 바꾸지 않는다."""
    for receiver, result in signal.send_robust(**kwargs):
        if isinstance(result, Exception):
            ops_log.error(
                "신호 받는 쪽 예외(%s): %s",
                getattr(receiver, "__qualname__", receiver),
                result,
                exc_info=result,
            )


# --- 변환(갈래를 읽는 곳은 여기뿐) ---


def as_kit_error(exc: BaseException) -> KitError | None:
    """예외를 키트 오류로. 바꿀 수 없으면 None(내부 오류). pydantic 인자 오류는 다루지 않는다."""
    if isinstance(exc, KitError):
        return exc
    if isinstance(exc, ValidationError):
        return InvalidArgs(_validation_message(exc), fields=_validation_fields(exc))
    if isinstance(exc, _DjangoPermissionDenied):
        return NotPermitted(str(exc))
    if isinstance(exc, Http404):
        return NotFound(str(exc))
    return None


def _validation_fields(exc: ValidationError) -> dict[str, list[str]]:
    """칸마다 오류 code 목록(오류 형식의 `fields` 는 code 다). code 가 없으면 `invalid`."""
    if hasattr(exc, "error_dict"):
        return {
            name: [item.code or "invalid" for item in items]
            for name, items in exc.error_dict.items()
        }
    return {"__all__": [item.code or "invalid" for item in exc.error_list]}


def _validation_message(exc: ValidationError) -> str:
    return "; ".join(str(message) for message in exc.messages) or "입력이 틀렸다"


ScopeNamer = Callable[["HttpRequest | None", str], "str | None"]
_scope_namers: list[ScopeNamer] = []


def register_scope_namer(namer: ScopeNamer) -> None:
    """거부 문장에 실을 스코프 이름을 고르는 함수(키트 `kit_auth`). None 이면 이름을 싣지 않는다."""
    _scope_namers[:] = [namer]


def outward_message(request: HttpRequest | None, error: KitError) -> str:
    """밖에 싣는 문장. 키트가 스코프 이름으로 지은 `InsufficientScope` 만 요청의 토큰 발급자 쪽
    이름으로 바꾼다 — HTTP 응답과 MCP 도구 결과가 같이 쓴다."""
    if isinstance(error, InsufficientScope) and error.scope and _scope_namers:
        return error.sentence(_scope_namers[0](request, error.scope))
    return str(error)


def http_answer(request: HttpRequest, error: KitError) -> JsonResponse:
    """키트 오류의 HTTP 응답 — 상태·본문 + `headers()`. 받는 쪽(감사)이 보안 기록을 남기도록
    `kit_error_answered` 를 보낸다."""
    kit_error_answered.send(sender=type(error), request=request, error=error)
    return error.response(outward_message(request, error))


def http_config_answer(request: HttpRequest, exc: ImproperlyConfigured) -> JsonResponse:
    """HTTP 경계의 설정 오류 — 500 `internal_error`(클래스 이름·메시지 없음) + 운영 로그·알림."""
    config_failure("http", exc)
    return error_response("internal_error", "내부 오류가 났다", 500)


@dataclass(frozen=True, slots=True)
class ToolFailure:
    """MCP `tools/call` 의 `isError` 결과와 감사 결과."""

    result: dict[str, object]
    audit: str
    code: str


def tool_result(error: KitError, request: HttpRequest | None = None) -> ToolFailure:
    """MCP 도구 오류 결과 `{code, message, fields}`(+공개 `extra`). 감사는 클래스의 `audit`."""
    message = outward_message(request, error)
    return ToolFailure(
        result={
            "content": [{"type": "text", "text": message}],
            "structuredContent": error_body(
                error.code, message, fields=error.fields, extra=error.extra
            ),
            "isError": True,
        },
        audit=error.audit,
        code=error.code,
    )


Phase = Literal["send", "run"]
Action = Literal["retry", "fail", "unknown"]


@dataclass(frozen=True, slots=True)
class Outcome:
    """워커가 할 일. `retry` — 재시도 간격대로(다 차면 끝), `fail` — 곧바로 `dead`/`failed`,
    `unknown` — 사람 확인 대기(Outbox `unknown`, 대체 발송 금지).

    `error` 는 행·콜백에 남길 글, `alert` 는 운영 알림, `security` 는 보안 기록."""

    action: Action
    error: str
    alert: bool = False
    security: bool = False


def worker_outcome(exc: BaseException, *, phase: Phase) -> Outcome:
    """워커 결과 표(spec/modules/core.md 「워커 결과」). `lookup` 단계 예외는 다루지 않는다 —
    지금 동작(처리기 예외 길)을 그대로 둔다(기존 결함 E1 #80).

    남길 글: `send` 단계에서 갈래 클래스 `Transient`·`Rejected`·`NeedsHuman` 자체(옛 Outbox
    `Retry`·`GiveUp`·`Uncertain` 자리)는 메시지만, 그 밖은 `클래스: 메시지`(지금 행에 남던 글
    그대로 — 호환 벡터). `run` 단계 `NeedsHuman` 은 `needs_human:<code>`."""
    if phase not in ("send", "run"):
        raise ValueError(f"worker_outcome: phase 는 send·run 이다({phase!r})")
    text = _worker_text(exc, phase)
    if is_config_error(exc):
        return Outcome("fail", text, alert=True)  # C2
    if not isinstance(exc, KitError):
        return Outcome("retry", text)  # 버그·예상 밖 예외 — 지금처럼 재시도
    branch = branch_of(exc)
    if branch is NeedsHuman:
        if phase == "send":
            return Outcome("unknown", text, alert=True)
        return Outcome("fail", f"needs_human:{exc.code}", alert=True)
    if branch in (Rejected, NotFound, Conflict, NotPermitted):
        return Outcome("fail", text, security=branch is NotPermitted)  # C1
    return Outcome("retry", text)  # Transient


def _worker_text(exc: BaseException, phase: Phase) -> str:
    if phase == "send" and type(exc) in (Transient, Rejected, NeedsHuman):
        return str(exc) or type(exc).__name__
    return f"{type(exc).__name__}: {exc}"


def worker_report(exc: BaseException, outcome: Outcome, *, source: str) -> None:
    """워커 결과의 곁가지 — 운영 알림(`alert`)·보안 기록 신호(`security`). `source` 는
    `outbox:<topic>`·`job:<key>` 처럼 어느 일거리인지(비밀 없음). 행 상태를 확정한 **뒤에**
    부른다 — 받는 쪽 예외는 로그만(`send_robust`)."""
    if isinstance(exc, ImproperlyConfigured):
        config_failure(f"worker {source}", exc)
    elif outcome.alert:
        ops_log.error("워커 %s 사람 확인 필요 — %s", source, outcome.error)
        _robust(kit_ops_alert, sender=type(exc), boundary=f"worker {source}", error=exc)
    if outcome.security and isinstance(exc, KitError):
        _robust(kit_worker_denied, sender=type(exc), error=exc, source=source)


def worker_gave_up(error: str, *, source: str) -> None:
    """재시도를 다 써서 끝났다 — 운영 로그·알림(워커 결과 표 「다 차면」)."""
    ops_log.error("워커 %s 재시도 소진: %s", source, error)
    _robust(kit_ops_alert, sender=None, boundary=f"worker {source}", error=error)


def worker_needs_human(error: str, *, source: str) -> None:
    """결과를 몰라 `unknown` 으로 끝났다(재조회 불가) — 운영 로그·알림(`NeedsHuman` 과 같다)."""
    ops_log.error("워커 %s 사람 확인 필요 — %s", source, error)
    _robust(kit_ops_alert, sender=None, boundary=f"worker {source}", error=error)


def cli_exit(exc: KitError | ImproperlyConfigured) -> CommandError:
    """관리 명령의 종료 — 종료 코드 1. 키트 오류는 code 와 메시지, 설정 오류는 원인(비밀 없음)
    + 운영 로그·알림."""
    if isinstance(exc, KitError):
        return CommandError(f"{exc.code}: {exc}", returncode=1)
    config_failure("cli", exc)
    return CommandError(f"설정 오류({type(exc).__name__}): {exc}", returncode=1)


# --- code 공유(계약표 「공유 허용」) ---

# 같은 code 를 여러 클래스가 선언해도 되는 것은 이 클래스 쌍뿐이다(경계·상태로 구분된다).
SHARED_CODES: Mapping[str, frozenset[str]] = {
    "invalid_token": frozenset(
        {"sandcorp_kit.auth.errors.InvalidResetToken", "sandcorp_kit.auth.resource.InvalidToken"}
    ),
}


def kit_error_classes() -> list[type[KitError]]:
    """불러온 `KitError` 하위 클래스 전부(갈래 포함), 모듈·이름 순."""
    found: set[type[KitError]] = set()
    stack: list[type[KitError]] = [KitError]
    while stack:
        for sub in stack.pop().__subclasses__():
            if sub not in found:
                found.add(sub)
                stack.append(sub)
    return sorted(found, key=qualified_name)


def qualified_name(cls: type) -> str:
    return f"{cls.__module__}.{cls.__qualname__}"


def shared_codes(classes: Sequence[type[KitError]]) -> dict[str, list[str]]:
    """「공유 허용」 밖에서 같은 code 를 **선언한** 클래스들.

    하위 클래스가 물려받은 것은 세지 않는다.
    """
    declared: dict[str, list[str]] = {}
    for cls in classes:
        if "code" in vars(cls):
            declared.setdefault(cls.code, []).append(qualified_name(cls))
    allowed = SHARED_CODES
    return {
        code: names
        for code, names in declared.items()
        if len(names) > 1 and frozenset(names) != allowed.get(code)
    }
