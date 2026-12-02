"""공개 데모 방어(K33 ③) — `SANDCORP_KIT["DEMO_PUBLIC"]` 가 있을 때만 일한다.

순서: 끈 입구 → IP 쓰기 한도 → 업로드 크기·일 한도 → PDF 한도 → 방문자 테넌트(로그인 때 만든다).
`AuthenticationMiddleware` 뒤, `TenantMiddleware` 앞에 둔다.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable

from django.http import HttpRequest, HttpResponse

from public import conf, limits, memory, resolver, visitors
from public.errors import DemoDisabled, RateLimited
from sandcorp_kit.audit.ip import client_ip
from sandcorp_kit.core.errors import KitError, Rejected, http_answer

WRITES = frozenset({"POST", "PUT", "PATCH", "DELETE"})
LOGIN = "/kit/auth/login/"
UPLOADS = "/kit/storage/uploads"
OBJECTS = "/kit/storage/o/"
# 업로드 입구 — 파일을 받는 모든 길(저장소 업로드 시작·엑셀 가져오기)이 크기·일 한도를 나눠 쓴다.
SHEET_UPLOADS = re.compile(r"^/kit/sheets/specs/[^/]+/imports$")
# PDF 렌더링 입구 — 발행·재시도와 견적·계약·정산 문서가 분당 한도를 나눠 쓴다.
PDF_PATHS = re.compile(
    r"^/(api/bookings/\d+/(quote|contract)|api/settlements/[^/]+/document"
    r"|kit/documents/documents(/[^/]+/retry)?)$"
)
MINUTE = 60
DAY = 24 * 60 * 60


class PublicDemoMiddleware:
    def __init__(self, get_response: Callable[[HttpRequest], HttpResponse]) -> None:
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        if not conf.enabled():
            return self.get_response(request)
        memory.reclaim_if_due()
        try:
            self._guard(request)
        except KitError as error:
            response: HttpResponse = http_answer(request, error)
        else:
            response = self.get_response(request)
            slug = getattr(request, resolver.ATTR, None)
            if isinstance(slug, str):
                response.set_cookie(
                    conf.COOKIE,
                    visitors.sign(slug),
                    max_age=conf.limits().visitor_ttl,
                    httponly=True,
                    samesite="Lax",
                    secure=request.is_secure(),
                )
        response["X-Robots-Tag"] = "noindex, nofollow"
        return response

    def _guard(self, request: HttpRequest) -> None:
        path = request.path
        if path.startswith(conf.BLOCKED_PREFIXES):
            raise DemoDisabled("공개 데모에서는 쓸 수 없다")
        if request.method not in WRITES:
            return
        ip = client_ip(request)
        rule = limits_for(request)
        for kind, window, limit in rule:
            retry = limits.hit(kind, ip, window=window, limit=limit)
            if retry is not None:
                raise RateLimited("요청이 너무 많다", retry_after=retry)
        if path == UPLOADS:
            memory.ensure_room(_check_upload_size(request))
        elif path.startswith(OBJECTS) or SHEET_UPLOADS.match(path):
            _check_body_length(request)
            memory.ensure_room(_content_length(request))
        elif PDF_PATHS.match(path):
            memory.ensure_room(conf.limits().pdf_reserve_bytes)  # 만들어질 PDF 의 예약분
        if path == LOGIN:
            self._visitor(request)

    def _visitor(self, request: HttpRequest) -> None:
        cookie = request.COOKIES.get(conf.COOKIE)
        slug = visitors.unsign(cookie) if cookie else None
        if slug is None or visitors.active(slug) is None:
            slug = visitors.create().tenant.slug
        setattr(request, resolver.ATTR, slug)


def limits_for(request: HttpRequest) -> list[tuple[str, int, int]]:
    """이 요청에 걸 한도 — (이름, 창 초, 횟수)."""
    cfg = conf.limits()
    rules = [("write", MINUTE, cfg.write_per_minute)]
    if request.path == UPLOADS or SHEET_UPLOADS.match(request.path):
        rules.append(("upload", DAY, cfg.uploads_per_day))
    if request.method == "POST" and PDF_PATHS.match(request.path):
        rules.append(("pdf", MINUTE, cfg.pdf_per_minute))
    return rules


def _check_upload_size(request: HttpRequest) -> int:
    """올리려는 크기(JSON `size`)를 확인해 돌려준다 — 모르면 0."""
    limit = conf.limits().upload_max_bytes
    try:
        body = json.loads(request.body or b"{}")
    except ValueError:
        return 0
    size = body.get("size") if isinstance(body, dict) else None
    if not isinstance(size, int):
        return 0
    if size > limit:
        raise _too_large()
    return max(size, 0)


def _content_length(request: HttpRequest) -> int:
    length = request.headers.get("Content-Length", "0")
    return int(length) if length.isdigit() else 0


def _check_body_length(request: HttpRequest) -> None:
    if _content_length(request) > conf.limits().upload_max_bytes:
        raise _too_large()


def _too_large() -> Rejected:
    return Rejected(
        "공개 데모는 1MB 까지만 올릴 수 있다",
        code="upload_rejected",
        fields={"size": ["too_large"]},
    )
