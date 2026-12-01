from django.apps import AppConfig


class NotifyConfig(AppConfig):
    name = "sandcorp_kit.notify"
    label = "kit_notify"
    default_auto_field = "django.db.models.BigAutoField"

    def ready(self) -> None:
        from sandcorp_kit.core import outbox
        from sandcorp_kit.notify import checks, delivery  # noqa: F401 — 점검 등록

        outbox.register(delivery.TOPIC, delivery.SendHandler())
        outbox.register(delivery.STATUS_TOPIC, delivery.StatusHandler())
        from sandcorp_kit.core.ext.bindings import RECORDS

        RECORDS.register("notify.message", delivery.pending_messages)
