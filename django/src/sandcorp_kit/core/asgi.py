"""ASGI 기동 — 키트 점검을 돈 뒤에만 앱을 낸다(M0.1 「적재 시점」, WSGI 와 같다).

`manage.py` 명령은 system check 가 막지만 uvicorn·daphne 은 check 를 돌지 않는다. 여기서 키트 점검
(`kit_*` 의 오류 수준)을 돌려 구성 오류면 기동하지 않는다. 네트워크 `health` 는 부르지 않는다.
쓰는 쪽: `DJANGO_SETTINGS_MODULE` 을 둔 뒤 `from sandcorp_kit.core.asgi import application`.
"""

from __future__ import annotations

from django.core.handlers.asgi import ASGIHandler

from sandcorp_kit.core.startup import refuse_misconfigured


def get_application() -> ASGIHandler:
    import django
    from django.core.asgi import get_asgi_application

    django.setup(set_prefix=False)
    refuse_misconfigured()
    return get_asgi_application()


application = get_application()
