"""데모 주체의 스코프. 역할·배정(K05)이 오기 전까지 Django 권한을 스코프로 바꾼다."""

from dataclasses import replace

from django.http import HttpRequest

from booking.models import CONFIRM_BOOKING, READ_CONTACT
from sandcorp_kit.core.errors import Unauthenticated
from sandcorp_kit.core.principal import Principal
from sandcorp_kit.core.tenancy import request_principal


def demo_principal(request: HttpRequest) -> Principal:
    """로그인한 주체. 없으면 401 `unauthenticated`."""
    principal = request_principal(request)
    if principal is None:
        raise Unauthenticated("로그인이 필요하다")
    scopes = {scope for perm, scope in _PERM_SCOPES.items() if request.user.has_perm(perm)}
    return replace(principal, scopes=principal.scopes | scopes) if scopes else principal


_PERM_SCOPES = {
    "booking.read_contact": READ_CONTACT,
    "booking.confirm_booking": CONFIRM_BOOKING,
}
