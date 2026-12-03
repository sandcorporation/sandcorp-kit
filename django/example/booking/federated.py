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


ALLOWED_GROUP = "head-office"


def allow_federated(access: AccessToken) -> bool:
    """요청마다 묻는 허용 판정(`ALLOW_FEDERATED_USER`) — 사번이 지금도 본사 명단(그룹)에 있어야
    한다. 명단에서 빼면 이미 연결된 사람도 다음 요청부터 403 이다."""
    return get_user_model().objects.filter(username=access.sub, groups__name=ALLOWED_GROUP).exists()


log = logging.getLogger("booking.auth")


def log_rejection(request: HttpRequest, reason: str) -> None:
    """Bearer 가 401 로 거절된 사유(`ON_BEARER_REJECTED`) — 경로와 닫힌 사유 코드만 남긴다."""
    log.info("bearer rejected: %s %s", request.path, reason)
