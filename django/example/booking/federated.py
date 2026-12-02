"""본사 IdP 첫 연결 정책 — 사번(`sub`)과 같은 사용자 이름이 이미 있으면 그 사용자에 묶는다.

두 요청이 동시에 첫 연결을 하면 이 함수가 둘 다 돈다. 같은 입력에는 같은 사용자를 돌려준다(멱등).
"""

import logging

from django.contrib.auth import get_user_model
from django.contrib.auth.models import AbstractBaseUser
from django.http import HttpRequest

from sandcorp_kit.auth.tokens import AccessToken


def first_federated(access: AccessToken) -> AbstractBaseUser | None:
    return get_user_model().objects.filter(username=access.sub).first()


log = logging.getLogger("booking.auth")


def log_rejection(request: HttpRequest, reason: str) -> None:
    """Bearer 가 401 로 거절된 사유(`ON_BEARER_REJECTED`) — 경로와 닫힌 사유 코드만 남긴다."""
    log.info("bearer rejected: %s %s", request.path, reason)
