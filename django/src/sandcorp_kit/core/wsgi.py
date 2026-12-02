"""WSGI 기동 — 키트 점검을 돈 뒤에만 앱을 낸다(M0.1 「적재 시점」).

`manage.py` 명령은 system check 가 막지만 gunicorn 은 check 를 돌지 않는다. 여기서 키트 점검
(`kit_*` 의 오류 수준)을 돌려 구성 오류면 기동하지 않는다. 네트워크 `health` 는 부르지 않는다.
쓰는 쪽: `DJANGO_SETTINGS_MODULE` 을 둔 뒤 `from sandcorp_kit.core.wsgi import application`.
"""

from __future__ import annotations

from django.core.handlers.wsgi import WSGIHandler

from sandcorp_kit.core.startup import refuse_misconfigured, startup_problems

__all__ = ["application", "get_application", "startup_problems"]


def get_application() -> WSGIHandler:
    import django
    from django.core.wsgi import get_wsgi_application

    django.setup(set_prefix=False)
    refuse_misconfigured()
    return get_wsgi_application()


application = get_application()
