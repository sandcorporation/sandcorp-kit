"""소셜 길만 붙이는 시험용 urlconf — `only/` 는 기본, `nolink/` 는 연결(link) 끔."""

from django.urls import include, path

from sandcorp_kit.auth.http import social_urls

urlpatterns = [
    path("only/", include(social_urls())),
    path("nolink/", include(social_urls(link=False))),
]
