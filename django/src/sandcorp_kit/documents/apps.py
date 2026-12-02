from datetime import timedelta

from django.apps import AppConfig

# 문서 PDF 는 세무 근거가 될 수 있어 5년 보관한다(파기는 M13 보존 정책이 한다).
RETAIN = timedelta(days=365 * 5)
MAX_PDF_SIZE = 20 * 1024 * 1024


class DocumentsConfig(AppConfig):
    name = "sandcorp_kit.documents"
    label = "kit_documents"
    default_auto_field = "django.db.models.BigAutoField"

    def ready(self) -> None:
        from sandcorp_kit.documents import checks, defaults, service, signing  # noqa: F401 — 적재가 등록
        from sandcorp_kit.storage.policy import purpose, registered

        # 앱 적재가 시험 안에서 다시 돌아도 한 번만(봉인 뒤 중복 등록 방지)
        if registered(service.PURPOSE) is None:
            purpose(
                service.PURPOSE,
                max_size=MAX_PDF_SIZE,
                content_types=("application/pdf",),
                write_scope=service.SCOPE_ISSUE,
                read_scope=service.SCOPE_READ,
                retain=RETAIN,
            )
        if registered(signing.SIGNATURE_PURPOSE) is None:
            purpose(
                signing.SIGNATURE_PURPOSE,
                max_size=signing.MAX_SIGNATURE_IMAGE,
                content_types=("image/png",),
                write_scope=signing.SCOPE_SIGN,
                read_scope=service.SCOPE_READ,
                retain=RETAIN,
            )
