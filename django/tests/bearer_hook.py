"""`AUTH["ON_BEARER_REJECTED"]` 시험용 훅 — 받은 `(경로, 사유)` 를 쌓는다."""

from django.http import HttpRequest

seen: list[tuple[str, str]] = []
HOOK = "tests.bearer_hook.record"
BOOM = "tests.bearer_hook.boom"


def record(request: HttpRequest, reason: str) -> None:
    seen.append((request.path, reason))


def boom(request: HttpRequest, reason: str) -> None:
    seen.append((request.path, reason))
    raise RuntimeError("secret-token-value")
