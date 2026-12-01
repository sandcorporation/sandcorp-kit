from booking.access import demo_principal
from django.urls import include, path

from sandcorp_kit.audit.history import audit_urls

urlpatterns = [
    path("", include("sandcorp_kit.core.urls")),
    path("", include("booking.urls")),
    path("kit/audit/", include(audit_urls(demo_principal))),
]
