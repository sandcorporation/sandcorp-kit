from django.apps import AppConfig


class MailboxConfig(AppConfig):
    name = "sandcorp_kit.mailbox"
    label = "kit_mailbox"
    default_auto_field = "django.db.models.BigAutoField"

    def ready(self) -> None:
        from sandcorp_kit.mailbox import events, states  # noqa: F401 — 적재가 전이표·사건을 등록
