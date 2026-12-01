"""시험 하나의 본문 CPU 한도.

- call 단계의 CPU 시간(이 프로세스 + 자식 프로세스)만 잰다. 벽시계가 아니다.
- 한도는 TEST_CPU_LIMIT(초, 기본 1.0, 0 이면 끔). CI 는 1.5.
- 시험마다 junit 속성 `cpu_seconds` 를 남긴다.
- 넘으면 한도를 올리지 말고 원인을 줄인다.
"""

import os
import resource
import time
from collections.abc import Generator

import pytest

_CPU_LIMIT_SECONDS = float(os.environ.get("TEST_CPU_LIMIT", "1.0"))
_spent_key = pytest.StashKey[float]()


def _cpu_seconds() -> float:
    children = resource.getrusage(resource.RUSAGE_CHILDREN)
    return time.process_time() + children.ru_utime + children.ru_stime


@pytest.hookimpl(wrapper=True)
def pytest_runtest_call(item: pytest.Item) -> Generator[None, None, None]:
    started = _cpu_seconds()
    try:
        return (yield)
    finally:
        item.stash[_spent_key] = _cpu_seconds() - started


@pytest.hookimpl(wrapper=True)
def pytest_runtest_makereport(
    item: pytest.Item, call: pytest.CallInfo[None]
) -> Generator[None, pytest.TestReport, pytest.TestReport]:
    report = yield
    spent = item.stash.get(_spent_key, None)
    if report.when == "call" and spent is not None:
        # junitxml 은 teardown 보고서의 user_properties 를 쓰므로 item 과 report 양쪽에 넣는다.
        item.user_properties.append(("cpu_seconds", round(spent, 3)))
        report.user_properties.append(("cpu_seconds", round(spent, 3)))
        if _CPU_LIMIT_SECONDS > 0 and spent > _CPU_LIMIT_SECONDS and report.passed:
            report.outcome = "failed"
            report.longrepr = (
                f"시험 본문이 CPU {spent:.2f}초를 썼다 — 한도 {_CPU_LIMIT_SECONDS:g}초"
                " (TEST_CPU_LIMIT). 원인을 찾아 줄인다; 한도를 늘리지 않는다."
            )
    return report
