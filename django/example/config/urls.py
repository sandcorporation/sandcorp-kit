from django.urls import include, path

from sandcorp_kit.ai.http import ai_urls
from sandcorp_kit.audit.history import audit_urls
from sandcorp_kit.auth.http import auth_urls
from sandcorp_kit.auth.resource import resource_urls
from sandcorp_kit.auth.server import oauth_urls
from sandcorp_kit.commerce.http import commerce_urls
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

urlpatterns = [
    path("", include("sandcorp_kit.core.urls")),
    path("", include("booking.urls")),
    path("", include("public.urls")),
    path("kit/ai/", include(ai_urls(current_principal))),
    path("kit/audit/", include(audit_urls(current_principal))),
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
]
