"""소셜 길만 붙이는 시험용 urlconf — `only/` 는 기본, `nolink/` 는 연결(link) 끔.

`NinjaAPI` 둘을 기본값 아닌 네임스페이스로 붙인다 — 콜백 주소는 시작 요청이 지난 마운트의 것이다.
"""

from django.urls import path
from ninja import NinjaAPI

from sandcorp_kit.auth.http import social_router
from sandcorp_kit.core.api import install


def _mounted(namespace: str, prefix: str, *, link: bool) -> NinjaAPI:
    api = NinjaAPI(urls_namespace=namespace, docs_url=None, openapi_url=None)
    install(api)
    api.add_router(prefix, social_router(link=link))
    return api


urlpatterns = [
    path("", _mounted("kt-social-only", "only/", link=True).urls),
    path("", _mounted("kt-social-nolink", "nolink/", link=False).urls),
]
