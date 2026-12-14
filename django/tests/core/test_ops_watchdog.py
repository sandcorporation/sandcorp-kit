"""감시(M14 「상태 감시」, K32) — 확인·알림·재알림 한도·입구.

입구: 관리 명령 `kit_watchdog`(`--once`·`--dry-run`), 주기 한 바퀴 `watchdog.run_once`.
알림은 Outbox 를 거치지 않고 Slot `notify.channel` 로 바로 나간다(워커가 죽어 있어도).
"""

from __future__ import annotations

import io
import json
import logging
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import cast

import pytest
from django.conf import settings
from django.core.management import call_command
from django.db import InterfaceError, OperationalError
from django.test import Client, override_settings

from sandcorp_kit.ai.providers import FakeProvider
from sandcorp_kit.ai.slots import llm_provider
from sandcorp_kit.core import watchdog
from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.errors import Rejected
from sandcorp_kit.core.ext import health
from sandcorp_kit.core.ext.adapter import Health, HealthStatus
from sandcorp_kit.core.health import HEARTBEAT_WITHIN
from sandcorp_kit.core.models import Outbox, Tenant, WorkerHeartbeat
from sandcorp_kit.jobs.models import JobRun
from sandcorp_kit.notify import slots
from sandcorp_kit.notify.fake import FakeChannel

START = datetime(2026, 3, 10, 3, 0, tzinfo=UTC)
OPERATOR = "ops@example.com"


@pytest.fixture
def clock() -> Iterator[FixedClock]:
    with use_clock(FixedClock(START)) as value:
        assert isinstance(value, FixedClock)
        yield value


@pytest.fixture
def operator(db: None, tmp_path: Path) -> Iterator[Tenant]:
    """알림 채널을 해석할 운영 테넌트와 감시 설정(디스크는 늘 넉넉한 것으로 본다)."""
    tenant = Tenant.objects.create(slug="ops", name="운영")
    kit = {
        **settings.SANDCORP_KIT,
        "WATCHDOG": {
            "EMAIL": [OPERATOR],
            "TENANT": "ops",
            "STATE_FILE": str(tmp_path / "state.json"),
            "DISK": {"PATHS": [str(tmp_path)], "MIN_FREE_PERCENT": 0},
        },
    }
    health.forget()
    with override_settings(SANDCORP_KIT=kit):
        yield tenant
    health.forget()


@pytest.fixture
def mailbox() -> Iterator[FakeChannel]:
    channel = FakeChannel()
    with slots.channel.override({"email": channel, "sms": channel}):
        yield channel


def _beat(clock: FixedClock) -> None:
    WorkerHeartbeat.objects.update_or_create(worker_id="w1", defaults={"at": clock.now()})


def _conf(**extra: object) -> override_settings:
    kit = {**settings.SANDCORP_KIT}
    watch: dict[str, object] = cast(dict[str, object], kit["WATCHDOG"])
    kit["WATCHDOG"] = {**watch, **extra}
    return override_settings(SANDCORP_KIT=kit)


def test_healthy_system_stays_quiet(
    operator: Tenant, mailbox: FakeChannel, clock: FixedClock
) -> None:
    _beat(clock)
    report = watchdog.run_once()
    assert report.problems == []
    assert mailbox.sent == []


def test_worker_stop_alerts_once_then_renotifies_hourly(
    operator: Tenant, mailbox: FakeChannel, clock: FixedClock
) -> None:
    _beat(clock)
    clock.advance(HEARTBEAT_WITHIN.total_seconds() + 1)
    first = watchdog.run_once()
    assert [p.key for p in first.problems] == ["worker_stale"]
    assert len(mailbox.sent) == 1
    sent = mailbox.sent[0]
    assert (sent.channel, sent.recipient) == ("email", OPERATOR)
    assert "워커 박동" in sent.body
    for _ in range(5):  # 5분 주기로 30분 — 같은 알림 추가 0
        clock.advance(timedelta(minutes=5).total_seconds())
        assert watchdog.run_once().alerted == []
    assert len(mailbox.sent) == 1
    clock.advance(timedelta(minutes=36).total_seconds())  # 처음 알린 지 1시간이 지났다
    assert len(watchdog.run_once().alerted) == 1
    assert len(mailbox.sent) == 2


def test_resolved_problem_alerts_again_when_it_returns(
    operator: Tenant, mailbox: FakeChannel, clock: FixedClock
) -> None:
    clock.advance(timedelta(minutes=10).total_seconds())
    watchdog.run_once()  # 박동이 한 번도 없다
    _beat(clock)
    assert watchdog.run_once().problems == []  # 풀렸다 — 기록에서 잊는다
    clock.advance(HEARTBEAT_WITHIN.total_seconds() + 1)
    watchdog.run_once()
    assert len(mailbox.sent) == 2  # 1시간이 안 지났어도 새로 난 문제는 알린다


def test_alert_record_survives_a_restart(
    operator: Tenant, mailbox: FakeChannel, clock: FixedClock
) -> None:
    watchdog.run_once()
    path = watchdog.state_path()
    assert "worker_stale" in json.loads(path.read_text(encoding="utf-8"))["alerted"]
    assert watchdog.run_once().alerted == []  # 새 프로세스도 같은 기록을 읽는다
    assert len(mailbox.sent) == 1


def test_all_new_problems_go_out_in_one_mail(
    operator: Tenant, mailbox: FakeChannel, clock: FixedClock
) -> None:
    _beat(clock)
    Outbox.objects.create(
        topic="t",
        idempotency_key="k",
        due_at=START,
        status=Outbox.Status.DEAD,
        created_at=START,
    )
    JobRun.objects.create(
        key="nightly",
        run_slot="g",
        scheduled_for=START,
        status=JobRun.Status.FAILED,
        finished_at=START,
    )
    report = watchdog.run_once()
    assert {p.key for p in report.problems} == {"outbox_dead", "jobs_failed"}
    assert len(mailbox.sent) == 1
    assert "nightly" in mailbox.sent[0].body


def test_old_job_failures_age_out(
    operator: Tenant, mailbox: FakeChannel, clock: FixedClock
) -> None:
    _beat(clock)
    JobRun.objects.create(
        key="nightly",
        run_slot="g",
        scheduled_for=START,
        status=JobRun.Status.TIMEOUT,
        finished_at=START,
    )
    clock.advance(timedelta(days=2).total_seconds())
    _beat(clock)
    assert watchdog.run_once().problems == []


def test_unknown_messages_are_counted_across_tenants(
    operator: Tenant, mailbox: FakeChannel, clock: FixedClock
) -> None:
    from sandcorp_kit.core.context import with_tenant
    from sandcorp_kit.notify import service
    from sandcorp_kit.notify.models import Message, Template

    _beat(clock)
    for slug in ("a", "b"):
        tenant = Tenant.objects.create(slug=slug, name=slug)
        with with_tenant(tenant):
            Template(key="hello", channel="email", subject="안내", body="안녕").save()
            sent = service.send("hello", to=f"{slug}@example.com", vars={})
            Message.objects.filter(pk=sent.pk).update(status=Message.Status.UNKNOWN)
    mailbox.sent.clear()
    report = watchdog.run_once()
    assert [p.key for p in report.problems] == ["messages_unknown"]
    assert "2건" in report.problems[0].message


def test_low_disk_alerts(
    operator: Tenant, mailbox: FakeChannel, clock: FixedClock, tmp_path: Path
) -> None:
    _beat(clock)
    with _conf(DISK={"PATHS": [str(tmp_path)], "MIN_FREE_PERCENT": 101}):
        report = watchdog.run_once()
    assert [p.key for p in report.problems] == [f"disk_low:{tmp_path}"]


def _backup(path: Path, **record: object) -> override_settings:
    path.write_text(json.dumps(record), encoding="utf-8")
    kit = {**settings.SANDCORP_KIT, "BACKUP": {"STATUS_FILE": str(path), "DESTINATION": "/b"}}
    kit["WATCHDOG"] = settings.SANDCORP_KIT["WATCHDOG"]
    return override_settings(SANDCORP_KIT=kit)


@pytest.mark.parametrize(
    ("record", "expected"),
    [
        ({"finished_at": START.isoformat(), "ok": True}, []),
        ({"finished_at": (START - timedelta(hours=30)).isoformat(), "ok": True}, ["backup_old"]),
        ({"finished_at": START.isoformat(), "ok": False}, ["backup_failed"]),
        ({"nothing": 1}, ["backup_missing"]),
    ],
)
def test_backup_age_and_result(
    operator: Tenant,
    mailbox: FakeChannel,
    clock: FixedClock,
    tmp_path: Path,
    record: dict[str, object],
    expected: list[str],
) -> None:
    _beat(clock)
    with _backup(tmp_path / "backup.json", **record), _conf():
        assert [p.key for p in watchdog.run_once().problems] == expected


def test_backup_status_file_missing_is_a_problem(
    operator: Tenant, mailbox: FakeChannel, clock: FixedClock, tmp_path: Path
) -> None:
    _beat(clock)
    kit = {**settings.SANDCORP_KIT, "BACKUP": {"STATUS_FILE": str(tmp_path / "none.json")}}
    with override_settings(SANDCORP_KIT=kit):
        assert [p.key for p in watchdog.run_once().problems] == ["backup_missing"]


# --- 어댑터 health: 같은 계정이 연속 두 번 down 일 때만 ---


class Flaky(FakeProvider):
    status = HealthStatus.DOWN

    def health(self) -> Health:
        return Health(self.status, "HTTP 500")


def test_adapter_down_alerts_only_on_the_second_consecutive_down(
    operator: Tenant, mailbox: FakeChannel, clock: FixedClock
) -> None:
    _beat(clock)
    provider = Flaky()
    with llm_provider.override({"fake": provider}):
        assert watchdog.run_once().problems == []  # 한 번 down 은 알리지 않는다
        clock.advance(
            timedelta(minutes=16).total_seconds()
        )  # 같은 계정은 15분 안에 다시 부르지 않는다
        _beat(clock)
        report = watchdog.run_once()
    assert [p.key.split("|")[0] for p in report.problems] == ["health_down:ai.provider"]
    assert len(mailbox.sent) == 1


def test_a_recovered_adapter_resets_the_count(
    operator: Tenant, mailbox: FakeChannel, clock: FixedClock
) -> None:
    provider = Flaky()
    with llm_provider.override({"fake": provider}):
        _beat(clock)
        watchdog.run_once()
        provider.status = HealthStatus.OK
        clock.advance(timedelta(minutes=16).total_seconds())
        _beat(clock)
        watchdog.run_once()
        provider.status = HealthStatus.DOWN
        clock.advance(timedelta(minutes=16).total_seconds())
        _beat(clock)
        assert watchdog.run_once().problems == []  # 다시 처음부터 센다


@pytest.mark.parametrize("status", [HealthStatus.DEGRADED, HealthStatus.UNKNOWN])
def test_degraded_and_unknown_are_not_alerts(
    operator: Tenant, mailbox: FakeChannel, clock: FixedClock, status: HealthStatus
) -> None:
    provider = Flaky()
    provider.status = status
    with llm_provider.override({"fake": provider}):
        for _ in range(3):
            _beat(clock)
            assert watchdog.run_once().problems == []
            clock.advance(timedelta(minutes=16).total_seconds())


# --- 알림 길 ---


def test_alert_goes_to_sms_too_when_configured(
    operator: Tenant, mailbox: FakeChannel, clock: FixedClock
) -> None:
    with _conf(SMS=["010-0000-0001"]):
        watchdog.run_once()
    assert [(s.channel, s.recipient) for s in mailbox.sent] == [
        ("email", OPERATOR),
        ("sms", "01000000001"),  # 전화 채널은 숫자만(M0.2 ⑥)
    ]


def test_a_failed_send_is_retried_next_round(operator: Tenant, clock: FixedClock) -> None:
    broken = FakeChannel(fail=[Rejected("거절")])
    with slots.channel.override({"email": broken}):
        first = watchdog.run_once()
        assert first.failed and first.alerted == []
        clock.advance(timedelta(minutes=5).total_seconds())
        second = watchdog.run_once()  # 실패는 알렸다고 기록하지 않는다
    assert second.failed is False and len(second.alerted) == 1
    assert len(broken.sent) == 1


MARKER = "synthetic-secret-marker-0f3a"


def test_send_failure_logs_only_the_error_kind(
    operator: Tenant, clock: FixedClock, caplog: pytest.LogCaptureFixture
) -> None:
    broken = FakeChannel(fail=[RuntimeError(MARKER)])
    with slots.channel.override({"email": broken}), caplog.at_level("DEBUG"):
        assert watchdog.run_once().failed
    assert "RuntimeError" in caplog.text
    assert MARKER not in caplog.text
    assert all(r.exc_info is None for r in caplog.records)  # traceback 도 싣지 않는다


def test_a_dead_check_logs_only_the_error_kind(
    operator: Tenant,
    clock: FixedClock,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def explode() -> list[watchdog.Problem]:
        raise ValueError(MARKER)

    monkeypatch.setattr(watchdog, "check_outbox", explode)
    with caplog.at_level("DEBUG"):
        found = watchdog.problems({})
    assert any(p.key == "check_error:ValueError" for p in found)
    assert MARKER not in caplog.text
    assert all(r.exc_info is None for r in caplog.records)


# --- 로그 수준: 연결 오류는 두 바퀴 연속부터 error ---


_CMD = "sandcorp_kit.core.management.commands.kit_watchdog"


def _levels(caplog: pytest.LogCaptureFixture, text: str) -> list[int]:
    return [r.levelno for r in caplog.records if text in r.getMessage()]


def _no_secret(caplog: pytest.LogCaptureFixture) -> None:
    assert MARKER not in caplog.text
    assert all(r.exc_info is None for r in caplog.records)


@pytest.mark.parametrize("kind", [OperationalError, InterfaceError])
def test_connection_errors_warn_first_then_error_via_state_file(
    operator: Tenant,
    mailbox: FakeChannel,
    clock: FixedClock,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
    kind: type[Exception],
) -> None:
    broken = {"on": True}

    def check() -> list[watchdog.Problem]:
        if broken["on"]:
            raise kind(MARKER)
        return []

    monkeypatch.setattr(watchdog, "check_outbox", check)
    with caplog.at_level("DEBUG"):
        watchdog.run_once(notify=True)  # 1회
        watchdog.run_once(notify=True)  # 2회
        broken["on"] = False
        watchdog.run_once(notify=True)  # 정상 — 센 것을 지운다
        broken["on"] = True
        watchdog.run_once(notify=True)  # 다시 1회
    assert _levels(caplog, "감시 확인 실패") == [logging.WARNING, logging.ERROR, logging.WARNING]
    assert kind.__name__ in caplog.text
    _no_secret(caplog)


def test_non_connection_error_is_error_from_the_first_lap(
    operator: Tenant,
    clock: FixedClock,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def boom() -> list[watchdog.Problem]:
        raise ValueError(MARKER)

    monkeypatch.setattr(watchdog, "check_outbox", boom)
    with caplog.at_level("DEBUG"):
        watchdog.run_once(notify=False)
    assert _levels(caplog, "감시 확인 실패") == [logging.ERROR]
    _no_secret(caplog)


def _run_loop(
    monkeypatch: pytest.MonkeyPatch,
    errors: list[Exception | None],
    closer: Callable[[], None] = lambda: None,
) -> None:
    """루프를 `errors` 바퀴만 돌리고 끝낸다 — 자지 않고 `sleep` 에서 끊는다(DB 도 쓰지 않는다)."""
    monkeypatch.setattr(_CMD + ".close_old_connections", closer)
    laps = iter(errors)

    def fake_run(**kwargs: object) -> watchdog.Report:
        error = next(laps)
        if error is not None:
            raise error
        return watchdog.Report(problems=[])

    left = {"n": len(errors)}

    class Stop(Exception):
        pass

    def fake_sleep(seconds: float) -> None:
        left["n"] -= 1
        if left["n"] == 0:
            raise Stop

    monkeypatch.setattr(watchdog, "run_once", fake_run)
    monkeypatch.setattr(_CMD + ".time.sleep", fake_sleep)
    with pytest.raises(Stop):
        call_command("kit_watchdog", "--interval", "1", stdout=io.StringIO(), stderr=io.StringIO())


def test_command_loop_connection_errors_warn_first_then_error(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    with caplog.at_level("DEBUG"):
        _run_loop(
            monkeypatch,
            [OperationalError(MARKER), InterfaceError(MARKER), None, OperationalError(MARKER)],
        )
    assert _levels(caplog, "감시 한 바퀴 실패") == [logging.WARNING, logging.ERROR, logging.WARNING]
    _no_secret(caplog)


def test_command_loop_closes_old_connections_every_lap(monkeypatch: pytest.MonkeyPatch) -> None:
    closed: list[int] = []
    _run_loop(monkeypatch, [OperationalError(MARKER), None, None], lambda: closed.append(1))
    assert len(closed) == 3  # 바퀴마다, 바퀴를 시작하기 전에


def test_command_once_does_not_close_connections(monkeypatch: pytest.MonkeyPatch) -> None:
    closed: list[int] = []
    monkeypatch.setattr(_CMD + ".close_old_connections", lambda: closed.append(1))
    monkeypatch.setattr(watchdog, "run_once", lambda **kw: watchdog.Report(problems=[]))
    call_command("kit_watchdog", "--once", stdout=io.StringIO(), stderr=io.StringIO())
    assert closed == []


def test_command_loop_other_error_is_error_at_once(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    with caplog.at_level("DEBUG"):
        _run_loop(monkeypatch, [RuntimeError(MARKER)])
    assert _levels(caplog, "감시 한 바퀴 실패") == [logging.ERROR]
    _no_secret(caplog)


def test_command_once_connection_error_is_error_at_once(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom(**kwargs: object) -> watchdog.Report:
        raise OperationalError(MARKER)

    monkeypatch.setattr(watchdog, "run_once", boom)
    with caplog.at_level("DEBUG"), pytest.raises(SystemExit):
        call_command("kit_watchdog", "--once", stdout=io.StringIO(), stderr=io.StringIO())
    assert _levels(caplog, "감시 한 바퀴 실패") == [logging.ERROR]
    _no_secret(caplog)


def test_watchdog_does_not_touch_the_outbox(
    operator: Tenant, mailbox: FakeChannel, clock: FixedClock
) -> None:
    before = Outbox.objects.count()
    watchdog.run_once()
    assert mailbox.sent and Outbox.objects.count() == before


# --- 관리 명령 입구 ---


def test_command_once_sends_and_reports(
    operator: Tenant, mailbox: FakeChannel, clock: FixedClock
) -> None:
    out = io.StringIO()
    call_command("kit_watchdog", "--once", stdout=out)
    assert "worker_stale" in out.getvalue()
    assert "알림 1건" in out.getvalue()
    assert len(mailbox.sent) == 1


def test_command_dry_run_neither_sends_nor_records(
    operator: Tenant, mailbox: FakeChannel, clock: FixedClock
) -> None:
    out = io.StringIO()
    call_command("kit_watchdog", "--once", "--dry-run", stdout=out)
    assert "worker_stale" in out.getvalue()
    assert mailbox.sent == []
    assert not watchdog.state_path().exists()


def test_command_once_exits_1_when_nothing_reaches_the_operator(
    operator: Tenant, clock: FixedClock
) -> None:
    broken = FakeChannel(fail=[Rejected("거절")])
    with slots.channel.override({"email": broken}), pytest.raises(SystemExit) as exit_:
        call_command("kit_watchdog", "--once", stdout=io.StringIO(), stderr=io.StringIO())
    assert exit_.value.code == 1


def test_command_survives_an_unexpected_error(
    operator: Tenant, clock: FixedClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom(**kwargs: object) -> watchdog.Report:
        raise RuntimeError("secret-detail")

    monkeypatch.setattr(watchdog, "run_once", boom)
    err = io.StringIO()
    with pytest.raises(SystemExit):
        call_command("kit_watchdog", "--once", stdout=io.StringIO(), stderr=err)
    assert "RuntimeError" in err.getvalue()
    assert "secret-detail" not in err.getvalue()  # 오류 본문은 화면에 내지 않는다


def test_readyz_does_not_depend_on_the_watchdog(
    operator: Tenant, mailbox: FakeChannel, clock: FixedClock
) -> None:
    """감시가 한 번도 돌지 않았거나 죽어 있어도 `/readyz` 는 같다 — 판정에 끼지 않는다."""
    _beat(clock)
    response = Client().get("/readyz")
    assert "watchdog" not in response.json()["checks"]
    assert not watchdog.state_path().exists()
