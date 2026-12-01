"""관리 화면 — 운영 설정은 읽기 전용으로만 등록한다(spec/modules/core.md 「운영 설정」 입구 표).

값 바꾸기는 `core.ops.update_ops_settings`(PATCH `/kit/ops/settings`·`kit_ops set`)만 한다.
관리 화면 POST 로 바꾸기는 거부된다(추가·변경·삭제 권한 없음).
"""

from django.apps import apps
from django.contrib import admin
from django.db.models import Model
from django.http import HttpRequest

from sandcorp_kit.core.models import OpsSettingChange, OpsSettings


class ReadOnlyAdmin(admin.ModelAdmin):  # type: ignore[type-arg]  # 모델을 가리지 않는 바탕
    """쓰기 폼 없는 등록 — 상태 쓰기 검사기(S005)·`kit_core.E121` 이 이 바탕을 요구한다."""

    def has_add_permission(self, request: HttpRequest) -> bool:
        return False

    def has_change_permission(self, request: HttpRequest, obj: Model | None = None) -> bool:
        return False

    def has_delete_permission(self, request: HttpRequest, obj: Model | None = None) -> bool:
        return False


class OpsSettingsAdmin(ReadOnlyAdmin):
    list_display = ("scope_key", "version")


class OpsSettingChangeAdmin(ReadOnlyAdmin):
    list_display = ("at", "scope_key", "name", "via", "actor_sub")
    list_filter = ("via",)


# `django.contrib.admin` 이 없으면 등록하지 않는다(바탕 `ReadOnlyAdmin` 은 점검이 쓴다).
if apps.is_installed("django.contrib.admin"):
    admin.site.register(OpsSettings, OpsSettingsAdmin)
    admin.site.register(OpsSettingChange, OpsSettingChangeAdmin)
