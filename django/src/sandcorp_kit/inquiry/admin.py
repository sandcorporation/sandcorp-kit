"""문의 관리 화면(spec/modules/inquiry.md 「관리 화면」) — 읽기 전용(`ReadOnlyAdmin`).

- 보이는 것: 종류·상태·접수·처리 시각·답장 메일 상태, 이름·이메일·전화·연락처 원문·본문은
  **마스킹한 표시 칸**
  (`*_masked`)만. 암호문·원문 칸·봉인 열의 검색·필터·정렬은 없다. 복호 실패한 값은 표지로.
- 거르기: `status`·`kind`·`reply_status`·접수 기간. 처리 완료(`answer`)·닫기(`close`) 액션뿐 —
  서비스 함수를 불러 감사·접속기록·사건이 HTTP 와 같다. 추가·수정·삭제·내보내기·메일 답장은 없다.
- 권한: Django 권한 **그리고** 키트 스코프 — 목록·상세 `inquiry.read`, 연락처 칸은 칸마다
  `inquiry.read_contact`(없으면 그 칸이 목록·상세에서 빠진다), 액션 `inquiry.handle`. 스코프 없는
  staff 는 거부. 세션 주체와 스코프는 `admin_principal` 한 곳에서 `request.user` 로 산출한다.
- 열람 기록: 목록은 `view` 한 줄(건수), 상세는 `view` 한 줄(`target_id`), 액션은 서비스가 `update`.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any, ClassVar

from django.apps import apps
from django.contrib import admin, messages
from django.db.models import QuerySet
from django.http import HttpRequest, HttpResponse

from sandcorp_kit.core.admin import ReadOnlyAdmin
from sandcorp_kit.core.encfields import Unreadable, shown
from sandcorp_kit.core.errors import KitError, NotPermitted, Unauthenticated
from sandcorp_kit.core.fields import can_read, pii_policy
from sandcorp_kit.core.principal import Principal
from sandcorp_kit.core.tenancy import request_principal, session_principal
from sandcorp_kit.inquiry import reply_status, service
from sandcorp_kit.inquiry.models import SCOPE_HANDLE, SCOPE_READ, Inquiry
from sandcorp_kit.perm.check import check, require
from sandcorp_kit.perm.effective import with_scopes
from sandcorp_kit.privacy import access
from sandcorp_kit.privacy.models import AccessLog

CONTACT = ("name", "email", "phone", "contact")
SEALED = (*CONTACT, "body")
PLAIN = ("id", "kind", "status", "received_at", "answered_at", "closed_at", "handled_by")


def admin_principal(request: HttpRequest) -> Principal | None:
    """admin 요청의 키트 주체 — `request.user` → 멤버십 → 역할 스코프(실효 스코프). **이 한 곳**이
    admin 의 모든 권한 판단(목록·상세·액션·칸)의 근거다. 로그인이 없으면 None.

    키트 미들웨어(`ScopeMiddleware`)가 이미 채운 주체가 있으면 그것을, 없으면(미들웨어 밖의 호출)
    세션 사용자에서 만들어 스코프를 채운다. 문맥 테넌트가 없으면 스코프는 비어 있다."""
    found = request_principal(request)
    if found is None:
        found = session_principal(request)
        if found is None:
            return None
        found = with_scopes(found)
    return found


def _allowed(request: HttpRequest, scope: str) -> bool:
    who = admin_principal(request)
    return who is not None and bool(check(who, scope))


def _require(request: HttpRequest, scope: str) -> Principal:
    """없으면 보안 기록을 남기고 `NotPermitted`(403) — 로그인이 없으면 `Unauthenticated`."""
    who = admin_principal(request)
    if who is None:
        raise Unauthenticated("로그인이 필요하다")
    require(who, scope)
    return who


class ReplyStatusFilter(admin.SimpleListFilter):
    """답장 메일 발송 상태 — 연결 Message 의 상태에서 읽는 파생 값."""

    title = "답장 메일"
    parameter_name = "reply_status"

    def lookups(self, request: HttpRequest, model_admin: Any) -> list[tuple[str, str]]:
        return [(value, value) for value in reply_status.ALL]

    def queryset(self, request: HttpRequest, queryset: QuerySet[Inquiry]) -> QuerySet[Inquiry]:
        value = self.value()
        if value not in reply_status.ALL:
            return queryset
        return queryset.filter(reply_status.condition([value]))


class InquiryAdmin(ReadOnlyAdmin):
    # 봉인 열은 어느 칸에도 올리지 않는다 — 화면에는 마스킹한 표시 칸만.
    exclude = SEALED
    # 전이표가 쓰는 열 — 실제 칸 목록은 `get_readonly_fields`(스코프에 따라 줄인다)가 정한다.
    readonly_fields = ("status", "answered_at", "closed_at", "handled_by")
    search_fields = ()
    list_filter = ("status", "kind", ReplyStatusFilter, ("received_at", admin.DateFieldListFilter))
    ordering = ("-received_at", "-id")
    actions = ("answer_selected", "close_selected")
    list_select_related = False

    # 화면 거르기는 비봉인 칸(종류·상태·접수 시각)과 답장 상태로만 — 직접 만든 URL 도 같다.
    _LOOKUPS: ClassVar[Mapping[str, frozenset[str]]] = {
        "kind": frozenset({"exact"}),
        "status": frozenset({"exact"}),
        "received_at": frozenset({"gte", "lt"}),
    }

    def lookup_allowed(
        self, lookup: str, value: object, request: HttpRequest | None = None
    ) -> bool:
        if lookup == ReplyStatusFilter.parameter_name:
            return True
        field, _, operator = lookup.partition("__")
        return operator in self._LOOKUPS.get(field, frozenset())

    # --- 표시 칸(마스킹) ---

    def _masked(self, obj: Inquiry, name: str) -> str:
        value = getattr(obj, name)
        if isinstance(value, Unreadable):
            return str(shown(value))
        policy = pii_policy()
        kind = Inquiry.kit_fields[name].pii
        if policy is None or kind is None:  # privacy 앱이 없으면 설치 점검(E001)이 먼저 막는다
            return ""
        return str(policy.mask(kind, value) or "")

    @admin.display(description="이름")
    def name_masked(self, obj: Inquiry) -> str:
        return self._masked(obj, "name")

    @admin.display(description="이메일")
    def email_masked(self, obj: Inquiry) -> str:
        return self._masked(obj, "email")

    @admin.display(description="전화")
    def phone_masked(self, obj: Inquiry) -> str:
        return self._masked(obj, "phone")

    @admin.display(description="연락처 원문")
    def contact_masked(self, obj: Inquiry) -> str:
        return self._masked(obj, "contact")

    @admin.display(description="본문")
    def body_masked(self, obj: Inquiry) -> str:
        return self._masked(obj, "body")

    @admin.display(description="답장 메일")
    def reply_status_display(self, obj: Inquiry) -> str:
        cached: str | None = getattr(obj, "_reply_status", None)
        if cached is not None:
            return cached
        state = reply_status.by_message([obj.reply_message_id])
        if obj.reply_message_id is None:
            return reply_status.NONE
        return state.get(obj.reply_message_id, reply_status.NONE)

    def _columns(self, request: HttpRequest) -> list[str]:
        """이 요청의 주체가 볼 수 있는 칸 — 연락처 칸은 칸마다 `inquiry.read_contact`."""
        scopes = who.scopes if (who := admin_principal(request)) is not None else frozenset()
        columns = [*PLAIN]
        for name in CONTACT:
            if can_read(Inquiry, name, scopes):
                columns.append(f"{name}_masked")
        columns += ["body_masked", "reply_status_display"]
        return columns

    def get_list_display(self, request: HttpRequest) -> list[str | Callable[[Any], str | bool]]:
        return [*self._columns(request)]

    def get_fields(
        self, request: HttpRequest, obj: Inquiry | None = None
    ) -> list[str | list[str] | tuple[str, ...]]:
        return [*self._columns(request), "submitter_sub"]

    def get_readonly_fields(self, request: HttpRequest, obj: Inquiry | None = None) -> list[str]:
        return [*self._columns(request), "submitter_sub"]

    # --- 권한: Django 권한 그리고 키트 스코프 ---

    def has_module_permission(self, request: HttpRequest) -> bool:
        return super().has_module_permission(request) and _allowed(request, SCOPE_READ)

    def has_view_permission(self, request: HttpRequest, obj: Inquiry | None = None) -> bool:
        return super().has_view_permission(request, obj) and _allowed(request, SCOPE_READ)

    def has_handle_permission(self, request: HttpRequest) -> bool:
        """처리 액션(`permissions=["handle"]`) — 읽기 권한에 더해 `inquiry.handle`."""
        return (
            request.user.is_active
            and request.user.is_staff
            and self.has_view_permission(request)
            and _allowed(request, SCOPE_HANDLE)
        )

    # --- 열람 기록 ---

    def _viewed(
        self, request: HttpRequest, *, count: int, target_id: object = "", columns: list[str]
    ) -> None:
        access.record(
            AccessLog.Action.VIEW,
            target_type=Inquiry._meta.label,
            target_id=target_id,
            count=count,
            detail={"fields": [c.removesuffix("_masked") for c in columns if c in _MASKED]},
            principal=admin_principal(request),
        )

    def changelist_view(
        self, request: HttpRequest, extra_context: dict[str, Any] | None = None
    ) -> HttpResponse:
        _require(request, SCOPE_READ)
        response = super().changelist_view(request, extra_context)
        found = getattr(response, "context_data", None) or {}
        changelist = found.get("cl")
        if changelist is not None:  # 처리 액션의 되돌림(redirect)에는 목록이 없다
            rows = list(changelist.result_list)
            states = reply_status.by_message(r.reply_message_id for r in rows)
            for row in rows:
                state = (
                    reply_status.NONE
                    if row.reply_message_id is None
                    else states.get(row.reply_message_id, reply_status.NONE)
                )
                row._reply_status = state
            self._viewed(request, count=len(rows), columns=self._columns(request))
        return response

    def changeform_view(
        self,
        request: HttpRequest,
        object_id: str | None = None,
        form_url: str = "",
        extra_context: dict[str, Any] | None = None,
    ) -> HttpResponse:
        if object_id is None:  # 추가 — `has_add_permission` 이 늘 거부한다
            return super().changeform_view(request, object_id, form_url, extra_context)
        _require(request, SCOPE_READ)
        response = super().changeform_view(request, object_id, form_url, extra_context)
        shown_row = getattr(response, "context_data", None) or {}
        found = shown_row.get("original")
        if request.method == "GET" and found is not None:
            self._viewed(request, count=1, target_id=found.pk, columns=self._columns(request))
        return response

    # --- 처리 액션 — 서비스 함수(감사·접속기록 `update`·사건) ---

    def _handle(
        self,
        request: HttpRequest,
        queryset: QuerySet[Inquiry],
        run: Callable[[Principal, str], Inquiry],
        label: str,
    ) -> None:
        who = _require(request, SCOPE_HANDLE)
        done = refused = 0
        for pk in list(queryset.values_list("pk", flat=True)):
            try:
                run(who, pk)
                done += 1
            except NotPermitted:
                raise
            except KitError:  # 이미 처리됐거나(`Conflict`) 그 사이 없어졌다(`NotFound`)
                refused += 1
        if done:
            self.message_user(request, f"{done}건을 {label}했다", messages.SUCCESS)
        if refused:
            self.message_user(
                request, f"{refused}건은 지금 상태에서 {label}할 수 없다", messages.WARNING
            )

    @admin.action(description="처리 완료로 표시", permissions=["handle"])
    def answer_selected(self, request: HttpRequest, queryset: QuerySet[Inquiry]) -> None:
        self._handle(request, queryset, service.answer, "처리 표시")

    @admin.action(description="닫기", permissions=["handle"])
    def close_selected(self, request: HttpRequest, queryset: QuerySet[Inquiry]) -> None:
        self._handle(request, queryset, service.close, "닫기")


_MASKED = {f"{name}_masked" for name in SEALED}

# `django.contrib.admin` 이 없으면 등록하지 않는다(바탕 `ReadOnlyAdmin` 처럼).
if apps.is_installed("django.contrib.admin"):
    admin.site.register(Inquiry, InquiryAdmin)
