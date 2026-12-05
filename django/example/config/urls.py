from django.urls import include, path
from ninja import NinjaAPI

from sandcorp_kit.ai.http import ai_urls
from sandcorp_kit.audit.http import router as audit_router
from sandcorp_kit.auth.http import auth_urls
from sandcorp_kit.auth.resource import resource_urls
from sandcorp_kit.auth.server import oauth_urls
from sandcorp_kit.commerce.http import commerce_urls
from sandcorp_kit.core.api import install
from sandcorp_kit.core.ops_http import ops_urls
from sandcorp_kit.documents.http import documents_urls
from sandcorp_kit.inquiry.http import inquiry_urls
from sandcorp_kit.mcp.http import mcp_urls
from sandcorp_kit.notify.webhooks import webhook_urls
from sandcorp_kit.payments.http import payments_urls
from sandcorp_kit.payments.webhooks import webhook_urls as payments_webhook_urls
from sandcorp_kit.perm.check import current_principal
from sandcorp_kit.perm.http import perm_urls
from sandcorp_kit.privacy.http import privacy_urls
from sandcorp_kit.sheets.http import import_urls
from sandcorp_kit.storage.http import storage_urls
from sandcorp_kit.usage.http import usage_urls

# 키트 HTTP(django-ninja). 문서는 `/api/docs`.
api = NinjaAPI(title="booking-settlement", docs_url="/api/docs", openapi_url="/api/openapi.json")
install(api)
api.add_router("kit/audit/", audit_router(current_principal))

urlpatterns = [
    path("", include("sandcorp_kit.core.urls")),
    path("", include("booking.urls")),
    path("", include("public.urls")),
    path("kit/ai/", include(ai_urls(current_principal))),
    path("kit/auth/", include(auth_urls())),
    path("", include(resource_urls())),
    path("", include(oauth_urls())),
    path("", include(mcp_urls())),
    path(
        "", include(mcp_urls("mcp/async", asynchronous=True))
    ),  # ASGI 서비스용 같은 규칙의 async 판
    path("kit/notify/webhooks/", include(webhook_urls())),
    path("kit/ops/", include(ops_urls(current_principal))),
    path("kit/payments/webhooks/", include(payments_webhook_urls())),
    path("kit/payments/", include(payments_urls(current_principal))),
    path("kit/commerce/", include(commerce_urls(current_principal))),
    path("kit/documents/", include(documents_urls(current_principal))),
    path("kit/inquiry/", include(inquiry_urls(current_principal))),
    path("kit/perm/", include(perm_urls(current_principal))),
    path("kit/privacy/", include(privacy_urls(current_principal))),
    path("kit/sheets/", include(import_urls(current_principal))),
    path("kit/storage/", include(storage_urls(current_principal))),
    path("kit/usage/", include(usage_urls(current_principal))),
    # API 를 뿌리에 붙인다(경로가 `kit/…` 그대로). ninja 의 뿌리 안내 길이 있어 앱 URL 뒤에 둔다.
    path("", api.urls),
]
