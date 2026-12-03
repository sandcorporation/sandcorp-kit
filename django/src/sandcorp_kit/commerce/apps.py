from django.apps import AppConfig


class CommerceConfig(AppConfig):
    name = "sandcorp_kit.commerce"
    label = "kit_commerce"
    default_auto_field = "django.db.models.BigAutoField"

    def ready(self) -> None:
        # 적재가 전이표·사건·주문 해석기를 등록한다(봉인 전)
        from sandcorp_kit.commerce import orders, service  # noqa: F401
