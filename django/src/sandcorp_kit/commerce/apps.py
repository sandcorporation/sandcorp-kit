from django.apps import AppConfig


class CommerceConfig(AppConfig):
    name = "sandcorp_kit.commerce"
    label = "kit_commerce"
    default_auto_field = "django.db.models.BigAutoField"

    def ready(self) -> None:
        # 적재가 전이표·사건·주문 해석기·환불 정책을 등록한다(봉인 전)
        from sandcorp_kit.commerce import channel, orders, refunds, service  # noqa: F401
        from sandcorp_kit.core import outbox

        outbox.register(channel.TOPIC, channel.SyncHandler())
