"""Slack 관리 화면(spec/modules/slack.md 「입구 표」) — 읽기 전용 + `disconnect` 액션 하나.

- 보이는 것: 설치(team·상태·다시 연결 이유·시각)와 카드(채널·대상·상태). **봇 토큰은 칸으로도
  폼으로도 내지 않는다.** 설치 줄은 비테넌트 모델이라 문맥 테넌트의 줄만 보인다(다른 테넌트의
  줄은 목록에 없고 직접 연 주소도 404).
- 권한: Django 권한 **그리고** 키트 스코프 — 보기 `slack.read`, 액션 `slack.manage`.
- 액션 `disconnect`: `service.disconnect` 를 불러 감사·전이표가 HTTP·명령과 같다.
  추가·수정·삭제·설치 시작은 없다(OAuth 로만 연결한다).
"""

from __future__ import annotations

from django.apps import apps
from django.contrib import admin, messages
from django.db.models import QuerySet
from django.http import HttpRequest

from sandcorp_kit.core.admin import ReadOnlyAdmin
from sandcorp_kit.core.context import current_tenant_or_none
from sandcorp_kit.core.errors import KitError, NotPermitted, Unauthenticated
from sandcorp_kit.core.principal import Principal
from sandcorp_kit.core.tenancy import request_principal, session_principal
from sandcorp_kit.perm.check import check, require
from sandcorp_kit.perm.effective import with_scopes
from sandcorp_kit.slack import service
from sandcorp_kit.slack.models import SlackCard, SlackInstallation


def admin_principal(request: HttpRequest) -> Principal | None:
    """admin 요청의 키트 주체 — admin 권한 판단의 근거 한 곳. 로그인이 없으면 None."""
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


class InstallationAdmin(ReadOnlyAdmin):
    list_display = (
        "team_id",
        "team_name",
        "tenant",
        "status",
        "reconnect_reason",
        "installed_at",
        "disconnected_at",
    )
    list_filter = ("status",)
    exclude = ("bot_token", "live_team_id", "live_tenant_id")
    readonly_fields = ("status",)
    actions = ("disconnect_selected",)
    list_select_related = ("tenant",)

    def get_queryset(self, request: HttpRequest) -> QuerySet[SlackInstallation]:
        found = super().get_queryset(request)
        tenant = current_tenant_or_none()
        return found.filter(tenant_id=tenant.pk) if tenant is not None else found.none()

    def has_module_permission(self, request: HttpRequest) -> bool:
        return super().has_module_permission(request) and _allowed(request, service.SCOPE_READ)

    def has_view_permission(self, request: HttpRequest, obj: object = None) -> bool:
        return super().has_view_permission(request, obj) and _allowed(request, service.SCOPE_READ)

    def has_disconnect_permission(self, request: HttpRequest) -> bool:
        """액션(`permissions=["disconnect"]`) — 보기 권한에 더해 `slack.manage`."""
        return (
            request.user.is_active
            and request.user.is_staff
            and self.has_view_permission(request)
            and _allowed(request, service.SCOPE_MANAGE)
        )

    @admin.action(description="연결 끊기", permissions=["disconnect"])
    def disconnect_selected(
        self, request: HttpRequest, queryset: QuerySet[SlackInstallation]
    ) -> None:
        who = admin_principal(request)
        if who is None:
            raise Unauthenticated("로그인이 필요하다")
        require(who, service.SCOPE_MANAGE)  # 거부하면 보안 기록을 남기고 403
        if not queryset.exists():
            return
        try:
            service.disconnect(who)  # 테넌트당 연결된 설치는 하나 — 고른 줄과 무관하게 그 하나
        except NotPermitted:
            raise
        except KitError:
            self.message_user(request, "연결된 Slack 설치가 없다", messages.WARNING)
            return
        self.message_user(request, "Slack 연결을 끊었다", messages.SUCCESS)


class CardAdmin(ReadOnlyAdmin):
    list_display = ("channel", "target_kind", "target_id", "last_state", "posted_at")
    list_filter = ("target_kind",)

    def has_module_permission(self, request: HttpRequest) -> bool:
        return super().has_module_permission(request) and _allowed(request, service.SCOPE_READ)

    def has_view_permission(self, request: HttpRequest, obj: object = None) -> bool:
        return super().has_view_permission(request, obj) and _allowed(request, service.SCOPE_READ)


# `django.contrib.admin` 이 없으면 등록하지 않는다(바탕 `ReadOnlyAdmin` 처럼).
if apps.is_installed("django.contrib.admin"):
    admin.site.register(SlackInstallation, InstallationAdmin)
    admin.site.register(SlackCard, CardAdmin)
