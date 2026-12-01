from django.apps import AppConfig


class McpConfig(AppConfig):
    name = "sandcorp_kit.mcp"
    label = "kit_mcp"
    default_auto_field = "django.db.models.BigAutoField"

    def ready(self) -> None:
        from django.utils.module_loading import autodiscover_modules

        autodiscover_modules("mcp_tools")  # 앱마다 `mcp_tools.py` 의 `@tool` 을 등록한다
