"""데모 시나리오 — 초대 링크. 원장이 링크를 만들어 보내고, 받은 사람이 로그인해 학원에 들어온다.

역할 선언과 「한 사람은 학원 하나」 정책은 `config/settings.py` 의 `SANDCORP_KIT["PERM"]`.
"""

import json
import logging
from typing import TYPE_CHECKING

import pytest
from django.contrib.auth.models import User
from django.test import Client

from sandcorp_kit.audit.models import AuditEvent
from sandcorp_kit.core.models import Membership, Tenant
from tests.people import login, member

if TYPE_CHECKING:
    from django.test.client import _MonkeyPatchedWSGIResponse as Response

pytestmark = pytest.mark.django_db

HANBIT = {"X-Tenant": "hanbit"}


def _post(
    client: Client, url: str, body: object, headers: dict[str, str] | None = None
) -> "Response":
    return client.post(url, body, content_type="application/json", headers=headers or {})


def test_director_invites_and_the_newcomer_joins_from_outside_the_tenant(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO)
    hanbit = Tenant.objects.create(slug="hanbit", name="한빛 수학학원")
    boss = member(hanbit, "boss", "owner")
    director = login(member(hanbit, "director", "admin"))
    User.objects.filter(username="director").update(first_name="지우")
    kim = Client()
    kim.force_login(User.objects.create(username="kim"))

    refused = _post(director, "/kit/perm/invites/", {"role": "owner"}, HANBIT)
    assert (refused.status_code, refused.json()["error"]) == (403, "role_protected")
    made = _post(director, "/kit/perm/invites/", {"role": "staff"}, HANBIT)
    assert (made.status_code, made["Cache-Control"]) == (201, "no-store")
    token = made.json()["token"]

    # 받는 사람은 테넌트 머리 없이 부른다.
    seen = _post(kim, "/kit/perm/invites/peek/", {"token": token})
    assert seen.json() == {
        "tenant": {"name": "한빛 수학학원"},
        "invited_by": "지우",
        "role": {"key": "staff", "name": "강사"},
        "expires_at": made.json()["expires_at"],
    }
    joined = _post(kim, "/kit/perm/invites/accept/", {"token": token})
    membership = Membership.objects.get(user__username="kim")
    assert joined.json() == {"tenant": "hanbit", "membership": membership.pk, "joined": True}
    assert kim.get("/api/bookings", headers=HANBIT).status_code == 200

    other = Client()
    other.force_login(User.objects.create(username="lee"))
    used = _post(other, "/kit/perm/invites/accept/", {"token": token})
    assert (used.status_code, used.json()["error"], used.json()["reason"]) == (
        409,
        "invite_unusable",
        "used",
    )

    spare = _post(director, "/kit/perm/invites/", {"role": "viewer"}, HANBIT).json()
    url = f"/kit/perm/invites/{spare['id']}/"
    assert director.delete(url, headers=HANBIT).status_code == 200
    canceled = _post(other, "/kit/perm/invites/peek/", {"token": spare["token"]})
    assert (canceled.status_code, canceled.json()["reason"]) == (409, "canceled")
    missing = _post(other, "/kit/perm/invites/peek/", {"token": "no-such-invite"})
    assert (missing.status_code, missing.json()["error"]) == (404, "not_found")
    assert boss.kit_roles.count() == 1

    audit = json.dumps(list(AuditEvent.objects.values()), default=str)
    for secret in (token, spare["token"]):
        assert secret not in audit and secret not in caplog.text


def test_academy_policy_refuses_a_member_of_another_academy() -> None:
    hanbit = Tenant.objects.create(slug="hanbit", name="한빛 수학학원")
    other = Tenant.objects.create(slug="saebom", name="새봄 학원")
    director = login(member(hanbit, "director", "admin"))
    teacher = login(member(other, "teacher", "staff"))
    token = _post(director, "/kit/perm/invites/", {"role": "staff"}, HANBIT).json()["token"]

    refused = _post(teacher, "/kit/perm/invites/accept/", {"token": token})

    assert (refused.status_code, refused.json()["error"]) == (409, "other_academy")
    assert not Membership.objects.filter(tenant=hanbit, user__username="teacher").exists()
    newcomer = Client()
    newcomer.force_login(User.objects.create(username="kim"))
    assert _post(newcomer, "/kit/perm/invites/accept/", {"token": token}).json()["joined"]
