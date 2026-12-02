from django.apps import AppConfig


class AuditConfig(AppConfig):
    name = "sandcorp_kit.audit"
    label = "kit_audit"
    default_auto_field = "django.db.models.BigAutoField"

    def ready(self) -> None:
        from sandcorp_kit.audit import (
            checks,  # noqa: F401 — 시스템 검사 등록
            security,
        )
        from sandcorp_kit.core.signals import kit_error_answered, kit_worker_denied

        kit_error_answered.connect(security.on_kit_error, dispatch_uid="kit_audit.security")
        kit_worker_denied.connect(security.on_worker_denied, dispatch_uid="kit_audit.worker")
