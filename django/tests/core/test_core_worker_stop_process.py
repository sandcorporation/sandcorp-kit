"""`kit_worker` 에 실제 SIGTERM 을 보낸다(spec/modules/core.md 「종료 신호」) — 쉬는 중,
짧은 일을 처리하는 중, 10초 안에 끝나지 않는 일을 처리하는 중(Outbox·예약 작업).

자식(`tests/worker_stop_child.py`)이 일을 시작하면 한 줄을 쓴다 — 그 줄을 받고 신호를 보낸다(고정
대기 없음). 일은 표준 입력의 막힌 읽기라 끊김이 실제 시스템 호출을 푼다. 끊는 시점은 자식 쪽에서
0.3초로 줄였다(기본 7초 — 시험이 7초 걸리지 않게). 자식은 가벼운 설정(코어·jobs,
SQLite 파일)으로 뜬다.
"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest

DJANGO_DIR = Path(__file__).resolve().parents[2]

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="SIGTERM·SIGALRM 은 POSIX 만")


def _stop(mode: str, tmp_path: Path, *, answer: bool = False) -> tuple[int, float, dict[str, Any]]:
    """자식을 띄워 일이 시작되길 기다리고 SIGTERM 을 보낸다. (종료 코드, 신호 뒤 걸린 초, 결과).
    `answer` 면 신호 직후 일이 기다리는 입력을 준다(짧은 일: 시간 안에 끝난다)."""
    env = {
        **os.environ,
        "STOP_DB": str(tmp_path / "worker.db"),
        "PYTHONPATH": str(DJANGO_DIR),
        "DJANGO_SETTINGS_MODULE": "tests.worker_stop_settings",
    }
    with subprocess.Popen(
        [sys.executable, "-m", "tests.worker_stop_child", mode],
        cwd=DJANGO_DIR,
        env=env,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    ) as child:
        assert child.stdin is not None and child.stdout is not None
        lines: list[str] = []
        try:
            for line in child.stdout:  # 일이 시작됐다는 줄을 받을 때까지 막힌다
                lines.append(line)
                if line.startswith("started"):
                    break
            sent_at = time.monotonic()
            child.send_signal(signal.SIGTERM)
            if answer:
                child.stdin.write("go\n")
                child.stdin.flush()
            rest = child.stdout.read()
            code = child.wait(timeout=10)
            elapsed = time.monotonic() - sent_at
        finally:
            if child.poll() is None:
                child.kill()
    lines += rest.splitlines(keepends=True)
    result = next(line for line in lines if line.startswith("RESULT "))
    return code, elapsed, json.loads(result.removeprefix("RESULT "))


def test_sigterm_while_idle_exits_zero_at_once(tmp_path: Path) -> None:
    code, elapsed, result = _stop("idle", tmp_path)
    assert code == 0
    assert elapsed < 2  # `--interval 30` 을 기다리지 않았다
    assert result["outbox"] == {} and result["jobs"] == []


def test_sigterm_during_a_short_job_finishes_it_and_gives_back_the_rest(tmp_path: Path) -> None:
    code, elapsed, result = _stop("short", tmp_path, answer=True)

    assert code == 0 and elapsed < 2
    rows = result["outbox"]
    assert rows["a"] == {"status": "done", "attempts": 1, "lookup_first": False, "locked": "none"}
    # 집어 두고 시작하지 않은 행: 시도가 늘지 않았고 임대가 없다
    assert rows["b"] == {
        "status": "pending",
        "attempts": 0,
        "lookup_first": False,
        "locked": "none",
    }
    assert result["sent"] == ["a"]  # b 는 시작하지 않았다
    assert result["next"]["outbox"] == {"b": False}  # 다음 워커가 바로 집는다


def test_sigterm_during_a_job_past_the_deadline_cuts_and_releases_the_outbox_rows(
    tmp_path: Path,
) -> None:
    code, elapsed, result = _stop("long", tmp_path)  # 일이 끝나지 않는다 — 끊긴다

    assert code == 0 and elapsed < 3
    rows = result["outbox"]
    # 도는 중이던 a: 시도는 셈에 들고(1), 밖으로 나갔을 수 있어 lookup 부터. 실패로 적히지 않았다
    assert rows["a"] == {"status": "pending", "attempts": 1, "lookup_first": True, "locked": "none"}
    # 시작하지 않은 b: 시도 0. 앞 워커가 죽은 c: 시도 1 그대로(셈 안 늘고) lookup 부터
    assert rows["b"] == {
        "status": "pending",
        "attempts": 0,
        "lookup_first": False,
        "locked": "none",
    }
    assert rows["c"] == {"status": "pending", "attempts": 1, "lookup_first": True, "locked": "none"}
    assert result["sent"] == ["a"]
    assert result["next"]["outbox"] == {
        "a": True,
        "b": False,
        "c": True,
    }  # 임대 만료를 기다리지 않는다


def test_sigterm_during_a_scheduled_job_past_the_deadline_cuts_and_lapses_the_run(
    tmp_path: Path,
) -> None:
    code, elapsed, result = _stop("job", tmp_path)

    assert code == 0 and elapsed < 3
    # 본문에 들어갔다 — 시도 1 은 셈에 들고 임대만 끝났다. 다음 워커가 바로 집어 다시 돈다(2)
    assert result["jobs"] == [
        {"status": "running", "attempts": 1, "locked": "past", "started_at": True}
    ]
    assert result["next"]["jobs"] == [[2, True]]


def test_sigterm_during_a_slow_alert_receiver_exits_in_time_and_keeps_the_result(
    tmp_path: Path,
) -> None:
    code, elapsed, result = _stop("alert", tmp_path)  # 수신자가 끝나지 않는다 — 상한에 끊긴다

    assert code == 0 and elapsed < 3
    rows = result["outbox"]
    # 결과(unknown)는 이미 커밋됐다 — 끊긴 알림이 행을 놓거나 다시 돌리지 않는다
    assert rows["a"] == {
        "status": "unknown",
        "attempts": 2,
        "lookup_first": False,
        "locked": "none",
    }
    # 시작하지 않은 b 는 놓였다
    assert rows["b"] == {
        "status": "pending",
        "attempts": 0,
        "lookup_first": False,
        "locked": "none",
    }
    assert result["sent"] == []  # a 는 다시 보내지 않았다(재조회 불가)
    assert result["next"]["outbox"] == {"b": False}
    # 빠진 알림이 어느 일의 것인지 로그에 남는다 — topic·종류만(본문 없음)
    dropped = [line for line in result["logs"] if "끝내지 못했다" in line]
    assert len(dropped) == 1 and "(stop.work) 사람 확인 알림" in dropped[0]


def test_sigterm_with_a_receiver_that_ignores_the_cut_abandons_and_still_exits_zero(
    tmp_path: Path,
) -> None:
    code, elapsed, result = _stop("stubborn", tmp_path)  # 끊김을 삼킨다 — 포기 상한이 푼다

    assert code == 0 and elapsed < 3
    rows = result["outbox"]
    assert rows["a"]["status"] == "unknown"  # 커밋된 결과는 그대로
    # 놓아주기를 포기했다 — b 는 임대가 끝날 때 다음 워커가 집는다(지금은 집히지 않는다)
    assert rows["b"]["status"] == "sending" and rows["b"]["locked"] == "future"
    assert result["next"]["outbox"] == {}
    assert any("놓아주기를 포기" in line for line in result["logs"])
