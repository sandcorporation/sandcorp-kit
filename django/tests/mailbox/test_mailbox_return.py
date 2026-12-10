"""콜백 뒤 `RETURN_URL` 질의 — `intent` 와 `connection`(spec/modules/mailbox.md 「OAuth」).

시작한 사람의 확인(서명·1회·세션·사람·권한)을 통과한 뒤의 끝에만 싣는다. 값은 state 줄에 묶인 것
(새 연결의 성공이면 방금 쓴 줄)뿐이라 다른 사람·다른 테넌트의 연결 id 는 어느 길로도 나가지 않는다.
"""

from __future__ import annotations

import pytest

from sandcorp_kit.core.clock import FixedClock
from sandcorp_kit.mailbox.models import MailConnection
from sandcorp_kit.mailbox.testing import FakeProviders
from tests.mailbox.conftest import Sites
from tests.mailbox.flow import (
    DASOM,
    RETURN_URL,
    callback,
    connect,
    extend_start,
    outcome,
    reconnect_start,
    start,
)

pytestmark = pytest.mark.django_db
MANAGE = "mailbox.manage"


def the_line() -> MailConnection:
    return MailConnection._base_manager.get()


def authorize_url(answer: object) -> str:
    assert answer.status_code == 200, answer.content  # type: ignore[attr-defined]
    url: str = answer.json()["authorize_url"]  # type: ignore[attr-defined]
    return url


def test_a_successful_connect_names_the_intent_and_the_new_line(
    sites: Sites, fakes: FakeProviders
) -> None:
    answer = connect(sites.staff(MANAGE), fakes)
    assert outcome(str(answer["Location"])) == {
        "mailbox": "connected",
        "intent": "connect",
        "connection": str(the_line().pk),
    }
    assert str(answer["Location"]).startswith(f"{RETURN_URL}?mailbox=connected&intent=connect&")


@pytest.mark.parametrize("provider", ["microsoft", "google"])
def test_reconnect_and_extend_name_their_line_on_success(
    sites: Sites, fakes: FakeProviders, provider: str
) -> None:
    manager = sites.staff(MANAGE)
    account = "adele" if provider == "microsoft" else "gina"
    connect(manager, fakes, account, provider=provider)
    line = the_line()
    url = authorize_url(reconnect_start(manager, line.pk))
    done = callback(manager, fakes.authorize(url, account=account))
    assert outcome(str(done["Location"])) == {
        "mailbox": "connected",
        "intent": "reconnect",
        "connection": str(line.pk),
    }
    if provider == "microsoft":
        url = authorize_url(extend_start(manager, line.pk))
        more = callback(manager, fakes.authorize(url, account=account))
        assert outcome(str(more["Location"])) == {
            "mailbox": "connected",
            "intent": "extend",
            "connection": str(line.pk),
        }


def test_failures_after_the_check_still_carry_what_the_state_is_bound_to(
    sites: Sites, fakes: FakeProviders
) -> None:
    manager = sites.staff(MANAGE)
    cancelled = callback(manager, fakes.authorize(start(manager), account="adele", deny=True))
    assert outcome(str(cancelled["Location"])) == {
        "mailbox": "error",
        "reason": "cancelled",
        "intent": "connect",
    }  # 새 연결은 아직 줄이 없다
    connect(manager, fakes)
    line = the_line()
    url = authorize_url(reconnect_start(manager, line.pk))
    mismatch = callback(manager, fakes.authorize(url, account="bob"))
    assert outcome(str(mismatch["Location"])) == {
        "mailbox": "error",
        "reason": "account_mismatch",
        "intent": "reconnect",
        "connection": str(line.pk),
    }
    url = authorize_url(extend_start(manager, line.pk))
    partial = callback(manager, fakes.authorize(url, account="adele", partial=True))
    assert outcome(str(partial["Location"])) == {
        "mailbox": "error",
        "reason": "scope_missing",
        "intent": "extend",
        "connection": str(line.pk),
    }


def test_the_admin_consent_failure_keeps_its_consent_url_after_the_new_keys(
    sites: Sites, fakes: FakeProviders
) -> None:
    manager = sites.staff(MANAGE)
    wanted = fakes.authorize(start(manager), account="adele", admin_consent="65001")
    found = outcome(str(callback(manager, wanted)["Location"]))
    assert list(found) == ["mailbox", "reason", "intent", "consent_url"]
    assert (found["reason"], found["intent"]) == ("admin_consent_required", "connect")


def test_an_account_held_by_another_tenant_never_shows_that_tenants_line(
    sites: Sites, fakes: FakeProviders
) -> None:
    other = sites.staff(MANAGE, tenant=sites.dasom)
    connect(other, fakes, headers=DASOM)
    theirs = MailConnection._base_manager.get()
    taken = connect(sites.staff(MANAGE), fakes)
    where = str(taken["Location"])
    assert outcome(where) == {"mailbox": "error", "reason": "account_taken", "intent": "connect"}
    assert str(theirs.pk) not in where and "connection" not in outcome(where)


def test_a_same_tenant_duplicate_shows_no_line_either(sites: Sites, fakes: FakeProviders) -> None:
    manager = sites.staff(MANAGE)
    connect(manager, fakes)
    again = outcome(str(connect(manager, fakes)["Location"]))
    assert again == {"mailbox": "error", "reason": "already_connected", "intent": "connect"}


def test_before_the_check_passes_nothing_of_the_state_is_shown(
    sites: Sites, fakes: FakeProviders
) -> None:
    manager = sites.staff(MANAGE)
    connect(manager, fakes)
    line = the_line()
    url = authorize_url(reconnect_start(manager, line.pk))
    query = fakes.authorize(url, account="adele")
    # 같은 테넌트의 다른 사람, 다른 테넌트 사람, 서명이 틀린 state — 모두 이유만
    for who in (
        sites.staff(MANAGE, name="lee"),
        sites.staff(MANAGE, tenant=sites.dasom),
    ):
        found = outcome(str(callback(who, query)["Location"]))
        assert found == {"mailbox": "error", "reason": "state_mismatch"}
        fresh = authorize_url(reconnect_start(manager, line.pk))
        query = fakes.authorize(fresh, account="adele")
    forged = outcome(str(callback(manager, {**query, "state": "x.y"})["Location"]))
    assert forged == {"mailbox": "error", "reason": "state_mismatch"}
    # 처음 사람이 이어서 쓰면 정상
    assert outcome(str(callback(manager, query)["Location"]))["connection"] == str(line.pk)


def test_an_expired_or_already_used_state_shows_nothing_of_the_state(
    sites: Sites, fakes: FakeProviders, clock: FixedClock
) -> None:
    manager = sites.staff(MANAGE)
    connect(manager, fakes)
    line = the_line()
    query = fakes.authorize(authorize_url(reconnect_start(manager, line.pk)), account="adele")
    first = outcome(str(callback(manager, query)["Location"]))
    assert first == {"mailbox": "connected", "intent": "reconnect", "connection": str(line.pk)}
    reused = outcome(str(callback(manager, query)["Location"]))  # 이미 쓴 state
    assert reused == {"mailbox": "error", "reason": "state_mismatch"}
    late = fakes.authorize(authorize_url(reconnect_start(manager, line.pk)), account="adele")
    clock.advance(11 * 60)  # STATE_TTL(10분) 지남
    expired = outcome(str(callback(manager, late)["Location"]))
    assert expired == {"mailbox": "error", "reason": "state_mismatch"}
