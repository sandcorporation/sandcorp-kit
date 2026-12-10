from django.urls import include, path
from ninja import NinjaAPI

from sandcorp_kit.ai.http import router as ai_router
from sandcorp_kit.audit.http import router as audit_router
from sandcorp_kit.auth.http import oauth_router, resource_router
from sandcorp_kit.auth.http import router as auth_router
from sandcorp_kit.auth.http import social_router as auth_social_router
from sandcorp_kit.commerce.http import router as commerce_router
from sandcorp_kit.core.api import install
from sandcorp_kit.core.http import health_router, ops_router
from sandcorp_kit.documents.http import router as documents_router
from sandcorp_kit.inquiry.http import router as inquiry_router
from sandcorp_kit.mailbox.http import router as mailbox_router
from sandcorp_kit.mcp.http import router as mcp_router
from sandcorp_kit.notify.http import webhook_router as notify_webhook_router
from sandcorp_kit.payments.http import router as payments_router
from sandcorp_kit.payments.http import webhook_router as payments_webhook_router
from sandcorp_kit.perm.check import current_principal
from sandcorp_kit.perm.http import router as perm_router
from sandcorp_kit.privacy.http import router as privacy_router
from sandcorp_kit.sheets.http import router as sheets_router
from sandcorp_kit.slack.http import router as slack_router
from sandcorp_kit.storage.http import router as storage_router
from sandcorp_kit.usage.http import router as usage_router

# 키트 HTTP(django-ninja). 문서는 `/api/docs`.
api = NinjaAPI(title="booking-settlement", docs_url="/api/docs", openapi_url="/api/openapi.json")
install(api)
api.add_router("", health_router())
api.add_router("", resource_router())
api.add_router("", oauth_router())
api.add_router("", mcp_router())
api.add_router("", mcp_router("mcp/async", asynchronous=True))  # ASGI 서비스용 같은 규칙의 async 판
api.add_router("kit/ai/", ai_router(current_principal))
api.add_router("kit/audit/", audit_router(current_principal))
api.add_router("kit/auth/", auth_router())
api.add_router("kit/auth/", auth_social_router())
api.add_router("kit/commerce/", commerce_router(current_principal))
api.add_router("kit/documents/", documents_router(current_principal))
api.add_router("kit/inquiry/", inquiry_router(current_principal))
api.add_router("kit/mailbox/", mailbox_router(current_principal))
api.add_router("kit/notify/webhooks/", notify_webhook_router())
api.add_router("kit/ops/", ops_router(current_principal))
api.add_router("kit/payments/", payments_router(current_principal))
api.add_router("kit/payments/webhooks/", payments_webhook_router())
api.add_router("kit/perm/", perm_router(current_principal))
api.add_router("kit/privacy/", privacy_router(current_principal))
api.add_router("kit/sheets/", sheets_router(current_principal))
api.add_router("kit/slack/", slack_router(current_principal))
api.add_router("kit/storage/", storage_router(current_principal))
api.add_router("kit/usage/", usage_router(current_principal))

urlpatterns = [
    path("", include("booking.urls")),
    path("", include("public.urls")),
    # API 를 뿌리에 붙인다(경로가 `kit/…` 그대로). ninja 의 뿌리 안내 길이 있어 앱 URL 뒤에 둔다.
    path("", api.urls),
]
