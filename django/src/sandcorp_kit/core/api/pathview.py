"""django-ninja **내부**에 기대는 유일한 파일(`ninja<2` 고정, 최저판·최신판 시험으로 지킨다).

공개 API 로 안 되는 것만 여기서 맡는다. 셋은 `PathView` 하위 클래스가 한다.

- 메서드를 고르기 전에 나가는 모드 꺼짐 404(`gate`)
- 빈 본문 405 + `Allow`(ninja 기본 405 는 본문이 있다)
- 경로 단위 `non_atomic_requests`

async 연산의 예외는 ninja 가 이벤트 루프 안에서 `api.on_exception`(동기)을 불러 답한다. 보안 오류의
기록(DB)이 거기서는 실패하므로 `seal` 이 async 연산을 감싸 DB 스레드에서 먼저 답한다.

CSRF 는 공개 API(`decorate_view(csrf_protect)`)로 연산마다 건다. ninja 콜백은 모두 `csrf_exempt` 라
이것이 없으면 CSRF 가 꺼진다. 위의 404·405 도 CSRF 보호 길이면 같은 검사를 먼저 지난다.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Collection, Mapping, Sequence
from functools import wraps
from typing import Any

from asgiref.sync import sync_to_async
from django.db import transaction
from django.http import HttpRequest, HttpResponseNotAllowed
from django.http.response import HttpResponseBase
from django.views.decorators.csrf import csrf_protect
from ninja import Router
from ninja.constants import NOT_SET
from ninja.decorators import decorate_view
from ninja.operation import Operation, PathView

from sandcorp_kit.core.api.install import kit_answer
from sandcorp_kit.core.apimarks import KIT_PATH_VIEW, KIT_REQUEST
from sandcorp_kit.core.errors import KitConfigError, KitError

# 이 길이 지금 없는 것이면 `KitError`(보통 `NotFound`)를 올린다. 설정만 읽는다(DB 를 쓰지 않는다).
Gate = Callable[[], None]
Respond = Callable[[HttpRequest], HttpResponseBase]


class KitPathView(PathView):
    """키트 길 하나. `clone()` 이 하위 클래스와 설정을 지켜 Router 를 여러 API 에 붙여도 남는다."""

    def __init__(
        self, *, csrf: bool, gate: Gate | None, non_atomic: bool, allow: Sequence[str] = ()
    ) -> None:
        super().__init__()
        self.csrf = csrf
        self.gate = gate
        self.non_atomic = non_atomic
        self.allow = tuple(allow)

    @classmethod
    def of(
        cls,
        base: PathView,
        *,
        csrf: bool,
        gate: Gate | None,
        non_atomic: bool,
        allow: Sequence[str] = (),
    ) -> KitPathView:
        view = cls(csrf=csrf, gate=gate, non_atomic=non_atomic, allow=allow)
        view.__dict__.update(base.__dict__)
        return view

    def clone(self) -> KitPathView:
        # 기본 `clone` 은 맨 `PathView` 를 만든다.
        return KitPathView.of(
            super().clone(),
            csrf=self.csrf,
            gate=self.gate,
            non_atomic=self.non_atomic,
            allow=self.allow,
        )

    def get_view(self) -> Callable[..., Any]:
        dispatch = super().get_view()
        view: Callable[..., Any]
        if self.is_async:

            async def async_view(request: HttpRequest, *args: Any, **kwargs: Any) -> Any:
                setattr(request, KIT_REQUEST, True)
                refusal = self._refusal(request)
                if refusal is not None:  # 거절 응답은 보안 기록(DB)을 남길 수 있다
                    return await sync_to_async(refusal)(request)
                return await dispatch(request, *args, **kwargs)

            view = async_view
        else:

            def sync_view(request: HttpRequest, *args: Any, **kwargs: Any) -> Any:
                setattr(request, KIT_REQUEST, True)
                refusal = self._refusal(request)
                if refusal is not None:
                    return refusal(request)
                return dispatch(request, *args, **kwargs)

            view = sync_view
        view.__dict__.update({"csrf_exempt": True, KIT_PATH_VIEW: self})
        if self.non_atomic:
            transaction.non_atomic_requests(view)
        return view

    def _refusal(self, request: HttpRequest) -> Respond | None:
        """연산까지 가지 않는 요청의 응답 만들기. 연산이 받을 요청이면 None."""
        respond: Respond | None = None
        if self.gate is not None:
            try:
                self.gate()
            except KitError as error:
                closed = error  # except 블록 밖에서는 이름이 사라진다

                def respond(request: HttpRequest) -> HttpResponseBase:
                    return self.operations[0].api.on_exception(request, closed)

        if respond is None:
            allowed = list(dict.fromkeys(m for op in self.operations for m in op.methods))
            if request.method in allowed:
                return None

            def respond(request: HttpRequest) -> HttpResponseBase:
                return HttpResponseNotAllowed(self.allow or allowed)

        return csrf_protect(respond) if self.csrf else respond


def kit_router(tag: str) -> Router:
    """키트 Router. 응답은 `exclude_unset` — 조건부 칸은 키째 빠진다. 끝에 `seal` 을 부른다."""
    return Router(tags=[tag], exclude_unset=True)


def seal(
    router: Router,
    *,
    exempt: Collection[str] = (),
    non_atomic: Collection[str] = (),
    gate: Gate | None = None,
    allow: Mapping[str, Sequence[str]] | None = None,
) -> Router:
    """연산을 다 등록한 Router 에 CSRF 와 `KitPathView` 를 씌운다.

    `exempt`·`non_atomic` 은 연산을 등록할 때 쓴 경로 문자열이다. `exempt` 밖의 길은 모두 CSRF
    보호다. `allow` 는 405 의 `Allow` 를 등록한 메서드와 다르게 낼 길이다(405 를 답하는 연산을 둔
    길). 연산은 `auth`(익명은 None)·`throttle=[]`·`response`·`operation_id`·`url_name` 을
    명시해야 한다 — 앱 전역 설정을 조용히 물려받지 않게 여기서 거부한다.
    """
    allow = allow or {}
    unknown = (set(exempt) | set(non_atomic) | set(allow)) - set(router.path_operations)
    if unknown:
        raise KitConfigError(f"Router 에 없는 경로: {sorted(unknown)}")
    for path, view in list(router.path_operations.items()):
        for operation in view.operations:
            _require_explicit(path, operation)
            # `decorate_view` 는 함수의 마지막 연산에 건다 — 함수를 나눠 쓰면 앞 연산이 빠진다.
            if getattr(operation.view_func, "_ninja_operation", operation) is not operation:
                raise KitConfigError(f"{operation.methods} {path}: 연산마다 함수를 따로 둔다")
            if path not in exempt:
                decorate_view(csrf_protect)(operation.view_func)
            if operation.is_async:
                operation.view_func = _answered_off_loop(operation.view_func)
        router.path_operations[path] = KitPathView.of(
            view,
            csrf=path not in exempt,
            gate=gate,
            non_atomic=path in non_atomic,
            allow=allow.get(path, ()),
        )
    return router


def _answered_off_loop(view: Callable[..., Awaitable[Any]]) -> Callable[..., Awaitable[Any]]:
    """async 연산의 키트 오류를 DB 스레드에서 답한다(`kit_answer` — 보안 기록이 DB 를 쓴다)."""

    @wraps(view)
    async def answered(request: HttpRequest, *args: Any, **kwargs: Any) -> Any:
        try:
            return await view(request, *args, **kwargs)
        except Exception as exc:
            response = await sync_to_async(kit_answer)(request, exc)
            if response is None:
                raise
            return response

    return answered


def _require_explicit(path: str, operation: Operation) -> None:
    missing = [
        name
        for name, unset in (
            ("auth", operation.auth_param is NOT_SET),
            ("throttle", operation.throttle_param is NOT_SET),
            ("response", operation.response_models.get(200) is NOT_SET),
            ("operation_id", not operation.operation_id),
            ("url_name", not getattr(operation, "url_name", "")),
        )
        if unset
    ]
    if missing:
        raise KitConfigError(f"{operation.methods} {path}: {', '.join(missing)} 를 명시한다")
