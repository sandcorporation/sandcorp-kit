from django.urls import include, path

urlpatterns = [
    path("", include("sandcorp_kit.core.urls")),
    path("", include("booking.urls")),
]
