from django.http import Http404, HttpRequest, HttpResponse, JsonResponse
from django.shortcuts import render
from django.views.decorators.csrf import ensure_csrf_cookie
from django.views.decorators.http import require_GET

from public import conf, josa, reset, resolver, visitors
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


@require_GET
@ensure_csrf_cookie
def home(request: HttpRequest) -> HttpResponse:
    """공개 데모의 첫 화면 — 체험 계정으로 들어가 대시보드로 넘어간다(프런트 `/login` 과 같다).

    이미지에는 Next 프런트가 없어 `/` 가 비어 있었다. 공개 모드가 아니면 없는 주소다.
    """
    if not conf.enabled():
        raise Http404
    accounts = [{"username": k, "button": f"{josa.euro(v)} 체험"} for k, v in conf.ACCOUNTS.items()]
    return render(
        request, "public/home.html", {"accounts": accounts, "password": conf.limits().password}
    )
