"""`answer` 대 `close` 겹침 — 두 연결이 같은 행에 겹쳐도 결과는 둘 중 하나이고 최종은 `closed`
(규약: spec/modules/inquiry.md 「상태」). 경합은 PostgreSQL·MySQL 에서만 약속한다."""

from __future__ import annotations

import threading
import time
from collections import Counter

import pytest
from django.db import connection

from sandcorp_kit.core import events
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.errors import KitError
from sandcorp_kit.core.events import EventEnvelope, subscriber
from sandcorp_kit.core.ext.testing import for_this_test
from sandcorp_kit.core.models import Outbox
from sandcorp_kit.inquiry import service
from sandcorp_kit.inquiry.events import ANSWERED, CLOSED
from sandcorp_kit.inquiry.models import SCOPE_HANDLE, Inquiry
from sandcorp_kit.inquiry.service import Submission, answer, close
from sandcorp_kit.privacy.models import AccessLog
from tests.inquiry_helpers import BODY, EMAIL, NAME, Sites, principal, received

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.skipif(connection.vendor == "sqlite", reason="경합 시험은 PostgreSQL·MySQL"),
]

ENTRY = Submission(name=NAME, email=EMAIL, body=BODY)
ROUNDS = 8


@pytest.fixture
def listening() -> None:
    """두 사건의 구독자 — 구독 행이 있어야 사건마다 Outbox 행이 생긴다."""
    for_this_test(events.SUBSCRIBERS.override({}, clear=True))

    def receive(envelope: EventEnvelope) -> None:
        return None

    for name in (ANSWERED, CLOSED):
        subscriber(name, group="t.inquiry_race")(receive)


def test_overlapping_answer_and_close_end_closed_with_one_success_per_edge(
    sites: Sites, listening: None
) -> None:
    who = principal(sites.hanbit, SCOPE_HANDLE, sub="kim")
    with with_tenant(sites.hanbit):
        made = [received(ENTRY, ip=f"198.51.100.{n}") for n in range(1, ROUNDS + 1)]
        # 사슬 머리(감사·접속기록)를 먼저 만든다 — 머리가 없을 때 동시 첫 기록은 MySQL 교착
        answer(who, received(ENTRY, ip="198.51.100.99").pk)
    outcomes: list[tuple[str, str, str]] = []
    errors: list[BaseException] = []
    guard = threading.Lock()

    def attempt(edge: str, pk: str, start: threading.Barrier) -> None:
        handle = answer if edge == "answer" else close
        verdict = "ok"
        try:
            start.wait()
            with with_tenant(sites.hanbit):
                handle(who, pk)
        except KitError as error:
            verdict = error.code
        except BaseException as error:  # 시험이 모은다
            with guard:
                errors.append(error)
            return
        finally:
            connection.close()
        with guard:
            outcomes.append((pk, edge, verdict))

    for inquiry in made:  # 라운드마다 새 행, 두 연결이 같은 순간에 부딪힌다
        start = threading.Barrier(2)
        pair = [
            threading.Thread(target=attempt, args=(edge, inquiry.pk, start))
            for edge in ("answer", "close")
        ]
        for thread in pair:
            thread.start()
        for thread in pair:
            thread.join(timeout=8)
    assert errors == []
    assert len(outcomes) == 2 * ROUNDS  # 둘 다 실패하거나 멈춘 연결이 없다
    for inquiry in made:
        got = {edge: verdict for pk, edge, verdict in outcomes if pk == inquiry.pk}
        # (a) answer 성공 + close 성공, (b) close 성공 + answer Conflict — 그 밖은 없다
        assert got in (
            {"answer": "ok", "close": "ok"},
            {"answer": "illegal_transition", "close": "ok"},
        )
    with with_tenant(sites.hanbit):
        rows = {i.pk: i for i in Inquiry.objects.filter(pk__in=[i.pk for i in made])}
        assert {r.status for r in rows.values()} == {"closed"}
        assert all(r.closed_at is not None for r in rows.values())
        answered = {pk for pk, edge, verdict in outcomes if edge == "answer" and verdict == "ok"}
        assert {pk for pk, r in rows.items() if r.answered_at is not None} == answered
        logs = Counter(
            (log.target_id, log.detail["edge"])
            for log in AccessLog.objects.filter(action="update", target_id__in=list(rows))
        )
    assert all(count == 1 for count in logs.values())  # 같은 간선 이중 성공 0
    assert sum(1 for (_pk, edge) in logs if edge == "close") == ROUNDS
    sent = Counter(
        (r.payload["envelope"]["name"], r.payload["envelope"]["payload"]["id"])
        for r in Outbox.objects.filter(topic=events.TOPIC)
    )
    for (
        inquiry
    ) in made:  # 간선마다 사건은 성공한 만큼 — 닫힘은 정확히 하나, 처리 표시는 성공했을 때만 하나
        assert sent[("inquiry.inquiry.closed", inquiry.pk)] == 1
        assert sent[("inquiry.inquiry.answered", inquiry.pk)] == int(inquiry.pk in answered)


def _lock_waiters() -> int:
    """행 잠금을 기다리는 트랜잭션 수(PostgreSQL·MySQL)."""
    sql = (
        "SELECT count(*) FROM pg_locks WHERE NOT granted"
        if connection.vendor == "postgresql"
        else "SELECT count(*) FROM performance_schema.data_lock_waits"
    )
    with connection.cursor() as cursor:
        cursor.execute(sql)
        row = cursor.fetchone()
    return int(row[0]) if row else 0


@pytest.mark.parametrize(("first", "second"), [("answer", "close"), ("close", "answer")])
def test_forced_overlap_first_holds_the_row_and_the_second_waits_then_decides(
    sites: Sites, listening: None, monkeypatch: pytest.MonkeyPatch, first: str, second: str
) -> None:
    """첫 연결이 UPDATE 를 쓰고 커밋하기 전에 멈춘 사이 둘째가 같은 행의 잠금을 기다리게 한다 —
    기다림이 시작된 뒤에야 첫 연결이 커밋한다(고정 대기 없이 잠금 대기를 본다)."""
    who = principal(sites.hanbit, SCOPE_HANDLE, sub="kim")
    with with_tenant(sites.hanbit):
        target = received(ENTRY, ip="198.51.100.1").pk
        answer(who, received(ENTRY, ip="198.51.100.2").pk)  # 사슬 머리를 먼저 만든다
    held = threading.Event()
    hold_action = {"answer": service.AUDIT_ANSWERED, "close": service.AUDIT_CLOSED}[first]
    real_audit = service._audit
    waited: list[bool] = []

    def audited(action: str, inquiry: Inquiry) -> None:
        real_audit(action, inquiry)
        if action == hold_action and inquiry.pk == target:
            held.set()  # UPDATE 를 썼고 아직 커밋 전이다
            deadline = time.monotonic() + 8
            while _lock_waiters() == 0 and time.monotonic() < deadline:
                threading.Event().wait(0.01)
            waited.append(_lock_waiters() > 0)

    monkeypatch.setattr(service, "_audit", audited)
    verdicts: dict[str, str] = {}

    def run(edge: str) -> None:
        handle = answer if edge == "answer" else close
        try:
            with with_tenant(sites.hanbit):
                handle(who, target)
            verdicts[edge] = "ok"
        except KitError as error:
            verdicts[edge] = error.code
        finally:
            connection.close()

    one = threading.Thread(target=run, args=(first,))
    one.start()
    assert held.wait(8)
    two = threading.Thread(target=run, args=(second,))
    two.start()
    one.join(timeout=12)
    two.join(timeout=12)
    assert waited == [True]  # 둘째가 정말 잠금을 기다렸다
    expected = {
        ("answer", "close"): {"answer": "ok", "close": "ok"},  # (a) 둘 다 성공
        ("close", "answer"): {"close": "ok", "answer": "illegal_transition"},  # (b)
    }[(first, second)]
    assert verdicts == expected
    with with_tenant(sites.hanbit):
        row = Inquiry.objects.get(pk=target)
        assert row.status == "closed"
        assert row.closed_at is not None
        assert (row.answered_at is not None) == (first == "answer")
        logged = Counter(
            log.detail["edge"]
            for log in AccessLog.objects.filter(action="update", target_id=target)
        )
    assert logged == Counter({"answer": 1, "close": 1} if first == "answer" else {"close": 1})
