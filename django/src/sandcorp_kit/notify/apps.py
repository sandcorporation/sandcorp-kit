from django.apps import AppConfig


class NotifyConfig(AppConfig):
    name = "sandcorp_kit.notify"
    label = "kit_notify"
    default_auto_field = "django.db.models.BigAutoField"

    def ready(self) -> None:
        from sandcorp_kit.core import outbox
        from sandcorp_kit.notify import delivery

        outbox.register(delivery.TOPIC, delivery.SendHandler())
