from django.apps import AppConfig


class PaymentsConfig(AppConfig):
    name = "sandcorp_kit.payments"
    label = "kit_payments"
    default_auto_field = "django.db.models.BigAutoField"

    def ready(self) -> None:
        from sandcorp_kit.core.ext.bindings import RECORDS
        from sandcorp_kit.payments import service, settlement  # noqa: F401 — 적재가 전이표를 등록

        # 앱 적재가 시험 안에서 다시 돌아도 한 번만(봉인 뒤 중복 등록 방지)
        if "payments" not in RECORDS:
            RECORDS.register("payments", service.record_source())
