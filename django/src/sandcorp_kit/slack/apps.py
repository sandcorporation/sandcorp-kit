from django.apps import AppConfig


class SlackConfig(AppConfig):
    name = "sandcorp_kit.slack"
    label = "kit_slack"
    default_auto_field = "django.db.models.BigAutoField"

    def ready(self) -> None:
        from sandcorp_kit.core import outbox
        from sandcorp_kit.slack import checks, handlers, states  # noqa: F401 — 전이표 선언·점검 등록

        outbox.register(handlers.TOPIC_INTERACTION, handlers.InteractionHandler())
        outbox.register(handlers.TOPIC_DRAW, handlers.DrawHandler())
        outbox.register(handlers.TOPIC_POST, handlers.PostHandler())
        outbox.register(handlers.TOPIC_REPLY, handlers.ReplyHandler())
