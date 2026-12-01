from django.urls import path

from sandcorp_kit.core import views

urlpatterns = [
    path("healthz", views.healthz, name="kit-healthz"),
    path("readyz", views.readyz, name="kit-readyz"),
]
