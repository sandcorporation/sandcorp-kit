from django.http import HttpRequest, HttpResponse, JsonResponse

from public import conf, reset, resolver, visitors
from sandcorp_kit.core.clock import now

ROBOTS = "User-agent: *\nDisallow: /\n"


def status(request: HttpRequest) -> JsonResponse:
    """공개 모드 여부와 머리띠 값(다음 초기화 시각·내 체험 공간 만료·체험 계정)."""
    if not conf.enabled():
        return JsonResponse({"public": False})
    cookie = request.COOKIES.get(conf.COOKIE)
    slug = visitors.unsign(cookie) if cookie else getattr(request, resolver.ATTR, None)
    visitor = visitors.active(slug) if isinstance(slug, str) else None
    return JsonResponse(
        {
            "public": True,
            "next_reset_at": reset.next_reset(now()).isoformat(),
            "visitor_expires_at": visitor.expires_at.isoformat() if visitor else None,
            "accounts": [{"username": k, "label": v} for k, v in conf.ACCOUNTS.items()],
            "password": conf.limits().password,
        }
    )


def robots(request: HttpRequest) -> HttpResponse:
    return HttpResponse(ROBOTS, content_type="text/plain; charset=utf-8")
