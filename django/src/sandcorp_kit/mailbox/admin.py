"""메일함 관리 화면(spec/modules/mailbox.md 「입구 표」) — 읽기 전용 + `disconnect` 액션 하나.

- 보이는 것: 연결 줄(공급자·주소·상태·이유·시각). **비밀 칸(`kit_fields` 의 `secret` — 접근·갱신
  토큰)과 delta 시작점(`cursors`)은 칸으로도 폼으로도 내지 않는다.** 문맥 테넌트의 줄만 보인다
  (다른 테넌트의 줄은 목록에 없고 직접 연 주소도 404).
- 권한: Django 권한 **그리고** 키트 스코프 — 보기 `mailbox.read`, 액션 `mailbox.manage`.
- 액션 `disconnect`: `service.disconnect` 를 불러 전이표·감사·Google 철회가 HTTP·명령과 같다.
  추가·수정·삭제·연결 시작은 없다(OAuth 로만 연결한다).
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
from sandcorp_kit.mailbox import service
from sandcorp_kit.mailbox.models import SCOPE_MANAGE, SCOPE_READ, MailConnection
from sandcorp_kit.perm.check import check, require
from sandcorp_kit.perm.effective import with_scopes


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


class ConnectionAdmin(ReadOnlyAdmin):
    list_display = ("address", "provider", "status", "reason", "reason_at", "connected_at")
    list_filter = ("status", "provider")
    exclude = (
        *(name for name, rule in MailConnection.kit_fields.items() if rule.secret),
        "cursors",
        "live_account_key",
    )
    readonly_fields = ("status",)
    actions = ("disconnect_selected",)

    def get_queryset(self, request: HttpRequest) -> QuerySet[MailConnection]:
        tenant = current_tenant_or_none()
        if tenant is None:
            return MailConnection.unscoped(reason="admin: 문맥 테넌트가 없으면 빈 목록").none()
        return MailConnection.objects.order_by("-connected_at", "pk")

    def has_module_permission(self, request: HttpRequest) -> bool:
        return super().has_module_permission(request) and _allowed(request, SCOPE_READ)

    def has_view_permission(self, request: HttpRequest, obj: object = None) -> bool:
        return super().has_view_permission(request, obj) and _allowed(request, SCOPE_READ)

    def has_disconnect_permission(self, request: HttpRequest) -> bool:
        """액션(`permissions=["disconnect"]`) — 보기 권한에 더해 `mailbox.manage`."""
        return (
            request.user.is_active
            and request.user.is_staff
            and self.has_view_permission(request)
            and _allowed(request, SCOPE_MANAGE)
        )

    @admin.action(description="연결 끊기", permissions=["disconnect"])
    def disconnect_selected(self, request: HttpRequest, queryset: QuerySet[MailConnection]) -> None:
        who = admin_principal(request)
        if who is None:
            raise Unauthenticated("로그인이 필요하다")
        require(who, SCOPE_MANAGE)  # 거부하면 보안 기록을 남기고 403
        done = 0
        for line in list(queryset):  # 문맥 테넌트의 줄만 들어온다(get_queryset)
            try:
                service.disconnect(who, line.pk)
            except NotPermitted:
                raise
            except KitError:  # 이미 끊긴 줄 등
                self.message_user(request, f"{line.address} 은(는) 이미 끊겼다", messages.WARNING)
                continue
            done += 1
        if done:
            self.message_user(request, f"메일함 연결 {done}건을 끊었다", messages.SUCCESS)


# `django.contrib.admin` 이 없으면 등록하지 않는다(바탕 `ReadOnlyAdmin` 처럼).
if apps.is_installed("django.contrib.admin"):
    admin.site.register(MailConnection, ConnectionAdmin)
