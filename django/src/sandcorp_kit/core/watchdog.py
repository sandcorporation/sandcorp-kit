"""감시(M14 「상태 감시」) — `manage.py kit_watchdog` 의 본체.

워커 밖의 별도 프로세스가 주기마다 한 바퀴(`run_once`)를 돈다. 확인: 워커 박동(90초 이내)·디스크·
백업 나이·Outbox `dead`·작업 실패·`unknown` 결제/메시지·어댑터 health(같은 계정 연속 두 번
`down`). 문제는 Outbox 를 거치지 않고 바로 알린다 — `notify.channel` 을 공통 해석 경계로 해석해
부른다(`DEMO_MODE`·fake 정책은 그대로 지난다). 같은 문제는 `RENOTIFY`(1시간)에 한 번만 다시 알린다.

설정 `SANDCORP_KIT["WATCHDOG"]`: `EMAIL`(받는 주소 목록)·`SMS`(선택)·`TENANT`(다중 테넌트에서 알림
채널을 해석할 테넌트 slug)·`STATE_FILE`(알림 기록, 프로세스를 다시 띄워도 이어진다)·`INTERVAL`(초)·
`RENOTIFY`(초)·`DISK`(`PATHS`·`MIN_FREE_PERCENT`)·`BACKUP_MAX_AGE`(초)·`JOB_FAILURE_WINDOW`(초).
이 모듈은 `/readyz` 에 끼지 않는다 — 감시가 죽어도 상태 판정은 그대로다.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import shutil
import tempfile
from collections.abc import Callable, Mapping
from contextlib import AbstractContextManager, nullcontext
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import cast

from django.apps import apps
from django.db import InterfaceError, OperationalError
from django.db.models import Max

from sandcorp_kit.core.clock import now
from sandcorp_kit.core.conf import kit_settings
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.deploy import backup_status_file
from sandcorp_kit.core.ext import health as health_rules
from sandcorp_kit.core.ext.adapter import HealthStatus
from sandcorp_kit.core.health import HEARTBEAT_WITHIN
from sandcorp_kit.core.models import Outbox, Tenant, WorkerHeartbeat

log = logging.getLogger("sandcorp_kit.watchdog")

INTERVAL = 300
RENOTIFY = 3600
DEFAULT_MIN_FREE_PERCENT = 10
DEFAULT_BACKUP_MAX_AGE = 26 * 3600
DEFAULT_JOB_FAILURE_WINDOW = 24 * 3600
DOWN_TWICE = 2
CONNECTION_ERRORS = (OperationalError, InterfaceError)  # DB 연결 오류 — 일시적일 수 있다


@dataclass(frozen=True, slots=True)
class Problem:
    key: str  # 같은 문제는 같은 키 — 재알림 간격을 이 키로 센다
    message: str  # 비밀·개인정보 없음


@dataclass(slots=True)
class Report:
    problems: list[Problem] = field(default_factory=list)
    alerted: list[Problem] = field(default_factory=list)  # 이번 바퀴에 알린 것
    failed: bool = False  # 알림을 보내려 했지만 한 곳도 닿지 못했다


def conf() -> Mapping[str, object]:
    value = kit_settings().get("WATCHDOG", {})
    return cast(Mapping[str, object], value) if isinstance(value, Mapping) else {}


def interval() -> float:
    return float(str(conf().get("INTERVAL", INTERVAL)))


def _seconds(name: str, default: int) -> timedelta:
    return timedelta(seconds=float(str(conf().get(name, default))))


def _addresses(name: str) -> list[str]:
    raw = conf().get(name) or []
    return [str(a) for a in raw] if isinstance(raw, list | tuple) else [str(raw)]


# --- 확인 ---


def check_worker(at: datetime) -> list[Problem]:
    last = WorkerHeartbeat.objects.aggregate(last=Max("at"))["last"]
    if last is None:
        return [Problem("worker_stale", "워커 박동이 한 번도 없다")]
    if at - last > HEARTBEAT_WITHIN:
        return [Problem("worker_stale", f"워커 박동이 {int((at - last).total_seconds())}초 전이다")]
    return []


def check_disk() -> list[Problem]:
    disk = conf().get("DISK", {})
    disk = cast(Mapping[str, object], disk) if isinstance(disk, Mapping) else {}
    paths = disk.get("PATHS") or ["/"]
    minimum = float(str(disk.get("MIN_FREE_PERCENT", DEFAULT_MIN_FREE_PERCENT)))
    found: list[Problem] = []
    for path in paths if isinstance(paths, list | tuple) else [paths]:
        try:
            usage = shutil.disk_usage(str(path))
        except OSError:
            found.append(Problem(f"disk_unreadable:{path}", f"디스크 {path} 를 읽을 수 없다"))
            continue
        free = usage.free * 100 / usage.total if usage.total else 0.0
        if free < minimum:
            found.append(Problem(f"disk_low:{path}", f"디스크 {path} 남은 공간 {free:.1f}%"))
    return found


def check_backup(at: datetime) -> list[Problem]:
    """`ops/backup.sh` 가 끝에 쓰는 결과 파일의 나이(설정이 없으면 점검 `kit_check` 의 몫)."""
    status = backup_status_file()
    if status is None:
        return []
    maximum = _seconds("BACKUP_MAX_AGE", DEFAULT_BACKUP_MAX_AGE)
    try:
        record = json.loads(status.read_text(encoding="utf-8"))
        finished = datetime.fromisoformat(str(record["finished_at"]))
        ok = bool(record.get("ok"))
    except (OSError, ValueError, KeyError, TypeError):
        return [Problem("backup_missing", "백업 결과 기록이 없거나 읽을 수 없다")]
    if not ok:
        return [Problem("backup_failed", "마지막 백업이 실패로 끝났다")]
    if finished.tzinfo is None or at - finished > maximum:
        return [
            Problem(
                "backup_old",
                f"마지막 백업이 {int((at - finished).total_seconds() // 3600)}시간 전이다",
            )
        ]
    return []


def _tenants() -> list[Tenant]:
    return list(Tenant.objects.order_by("slug"))


def _count_per_tenant(model_label: str, **filters: object) -> int:
    """테넌트 문맥마다 센다 — 우회(`unscoped`) 없이 모든 테넌트를 본다."""
    model = apps.get_model(model_label)
    total = 0
    for tenant in _tenants():
        with with_tenant(tenant):
            total += model.objects.filter(**filters).count()
    return total


def check_outbox() -> list[Problem]:
    dead = Outbox.objects.filter(status=Outbox.Status.DEAD).count()
    return [Problem("outbox_dead", f"Outbox dead {dead}건")] if dead else []


def check_jobs(at: datetime) -> list[Problem]:
    if not apps.is_installed("sandcorp_kit.jobs"):
        return []
    from sandcorp_kit.jobs.models import JobRun

    since = at - _seconds("JOB_FAILURE_WINDOW", DEFAULT_JOB_FAILURE_WINDOW)
    failed = JobRun.objects.filter(
        status__in=[JobRun.Status.FAILED, JobRun.Status.TIMEOUT], finished_at__gte=since
    )
    keys = sorted(set(failed.values_list("key", flat=True)))
    return [Problem("jobs_failed", f"실패한 작업: {', '.join(keys)}")] if keys else []


def check_unknown() -> list[Problem]:
    found: list[Problem] = []
    if apps.is_installed("sandcorp_kit.payments"):
        pays = _count_per_tenant("kit_payments.Payment", status="unknown")
        refunds = _count_per_tenant("kit_payments.Refund", status="unknown")
        if pays or refunds:
            found.append(
                Problem("payments_unknown", f"결과를 모르는 결제 {pays}건·환불 {refunds}건")
            )
    if apps.is_installed("sandcorp_kit.notify"):
        messages = _count_per_tenant("kit_notify.Message", status="unknown")
        if messages:
            found.append(Problem("messages_unknown", f"보냈는지 모르는 메시지 {messages}건"))
    return found


def check_health(state: dict[str, object]) -> list[Problem]:
    """어댑터 health — 같은 계정이 연속 두 번 `down` 이어야 문제다(`reused` 는 센 결과)."""
    raw = state.get("down", {})
    counts: dict[str, int] = dict(cast(Mapping[str, int], raw)) if isinstance(raw, Mapping) else {}
    seen: dict[str, int] = {}
    found: list[Problem] = []
    for result in health_rules.run(health_rules.targets()):
        key = f"{result.slot}|{result.adapter}|{result.account}"
        before = counts.get(key, 0)
        if result.health.status is not HealthStatus.DOWN:
            continue  # unknown·degraded 는 알리지 않는다 — `kit_slots list` 에만 보인다
        count = before if result.reused else before + 1
        seen[key] = count
        if count >= DOWN_TWICE:
            found.append(
                Problem(
                    f"health_down:{key}",
                    f"{result.slot} {result.adapter}/{result.alias} 가 연속 {count}번 down",
                )
            )
    state["down"] = seen
    return found


def connection_log_level(count: int) -> int:
    """연결 오류 바퀴 수에 따른 로그 수준 — 첫 바퀴는 warning, 연속 둘째부터 error."""
    return logging.WARNING if count < DOWN_TWICE else logging.ERROR


def problems(state: dict[str, object]) -> list[Problem]:
    at = now()
    raw_conn = state.get("conn_errors", 0)
    laps = raw_conn if isinstance(raw_conn, int) else 0
    lap_conn = laps + 1  # 이번 바퀴에 연결 오류가 나면 이 값이 연속 횟수다
    had_conn = False
    found: list[Problem] = []
    steps: list[Callable[[], list[Problem]]] = [
        lambda: check_worker(at),
        check_disk,
        lambda: check_backup(at),
        check_outbox,
        lambda: check_jobs(at),
        check_unknown,
        lambda: check_health(state),
    ]
    for step in steps:
        try:
            found.extend(step())
        except Exception as error:  # 확인 하나가 죽어도 나머지는 본다 — 죽은 확인도 문제다
            # 내용·traceback 은 싣지 않는다 — 예외 문구에 비밀·개인정보가 있을 수 있다(spec ops.md).
            if isinstance(error, CONNECTION_ERRORS):
                had_conn = True
                log.log(connection_log_level(lap_conn), "감시 확인 실패: %s", type(error).__name__)
            else:
                log.error("감시 확인 실패: %s", type(error).__name__)
            found.append(
                Problem(f"check_error:{type(error).__name__}", "감시 확인이 오류로 멈췄다")
            )
    if had_conn:
        state["conn_errors"] = lap_conn  # 바퀴 단위로 센다(--once 도 상태 파일로 이어진다)
    else:
        state.pop("conn_errors", None)
    return found


# --- 알림 기록(프로세스를 다시 띄워도 같은 문제를 다시 알리지 않는다) ---


def state_path() -> Path:
    raw = conf().get("STATE_FILE")
    return Path(str(raw)) if raw else Path(tempfile.gettempdir()) / "kit-watchdog-state.json"


def load_state() -> dict[str, object]:
    try:
        value = json.loads(state_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return cast(dict[str, object], value) if isinstance(value, dict) else {}


def save_state(state: Mapping[str, object]) -> None:
    path = state_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(state, sort_keys=True), encoding="utf-8")
        os.replace(tmp, path)
    except OSError as error:
        log.error("감시 알림 기록을 쓸 수 없다: %s", type(error).__name__)


def _due(key: str, alerted: Mapping[str, str], at: datetime) -> bool:
    raw = alerted.get(key)
    if raw is None:
        return True
    try:
        return at - datetime.fromisoformat(raw) >= _seconds("RENOTIFY", RENOTIFY)
    except ValueError:
        return True


# --- 알림(Outbox 를 거치지 않는다) ---


def send(found: list[Problem], at: datetime) -> bool:
    """메일(와 선택 SMS)을 Slot `notify.channel` 로 바로 보낸다. 한 곳이라도 닿으면 참."""
    from sandcorp_kit.notify.models import Message
    from sandcorp_kit.notify.slots import channel

    digest = hashlib.sha256("|".join(sorted(p.key for p in found)).encode()).hexdigest()[:16]
    bucket = int(at.timestamp() // _seconds("RENOTIFY", RENOTIFY).total_seconds())
    subject = f"[운영 알림] 문제 {len(found)}건"
    body = "\n".join(f"- {p.message}" for p in found)
    reached = False
    targets = [("email", a) for a in _addresses("EMAIL")] + [("sms", a) for a in _addresses("SMS")]
    for kind, recipient in targets:
        message = Message(
            channel=kind,
            recipient=recipient,
            subject=subject if kind == "email" else "",
            body=body if kind == "email" else f"{subject} {len(body)}자",
            idempotency_key=f"watchdog:{digest}:{bucket}:{kind}:{recipient}",
        )
        try:
            with _context():
                channel.resolve(kind).send(message)
            reached = True
        except Exception as error:  # 한 수신처 실패가 나머지를 막지 않는다
            log.error("감시 알림 %s 실패: %s", kind, type(error).__name__)  # 종류 이름만
    return reached


def _context() -> AbstractContextManager[object]:
    """알림 채널을 해석할 테넌트 문맥(단일 테넌트는 없다)."""
    slug = conf().get("TENANT")
    if not slug:
        return nullcontext()
    return with_tenant(Tenant.objects.get(slug=str(slug)))


def run_once(*, notify: bool = True) -> Report:
    """한 바퀴: 확인 → 새로 알릴 것(처음이거나 `RENOTIFY` 지난 것)만 한 통으로 → 기록 갱신."""
    at = now()
    state = load_state()
    report = Report(problems=problems(state))
    raw = state.get("alerted", {})
    alerted: dict[str, str] = dict(cast(Mapping[str, str], raw)) if isinstance(raw, Mapping) else {}
    alerted = {
        k: v for k, v in alerted.items() if k in {p.key for p in report.problems}
    }  # 풀린 것은 잊는다
    fresh = [p for p in report.problems if _due(p.key, alerted, at)]
    if notify and fresh:
        if send(fresh, at):
            report.alerted = fresh
            alerted.update({p.key: at.isoformat() for p in fresh})
        else:
            report.failed = True
    state["alerted"] = alerted
    if notify:
        save_state(state)
    return report
