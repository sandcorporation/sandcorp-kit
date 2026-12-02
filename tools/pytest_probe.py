"""시험 시간 계측 플러그인 — 질의·fixture·시험 앞 시간을 잰다(#192 사슬 1). 로컬·수동 실행 전용이다.

    cd django
    PYTHONPATH=../tools uv run --no-sync pytest -p pytest_probe [--probe-out=probe.json] [시험...]

CI 의 PR 검사 기본 경로에는 넣지 않는다(질의마다 시간을 재므로 시험 시간에 끼어든다). 켜면:

- 연결 계측: 기본 DB 연결의 `execute_wrapper` 로 질의 건수·시간(DB `execute` 만)을 종류
  (SELECT·INSERT·SAVEPOINT …)·단계(setup·call·teardown)·시험·fixture 별로 모은다.
  모양이 같은 질의(숫자·문자열을 지운 것)의 건수·시간 상위도 낸다 — 질의 줄이기(사슬 8)의
  후보 목록이다.
- fixture 별 시간: setup·teardown 각각의 「자기 몫」(안에서 불린 다른 fixture 의 시간을 뺀 것)과
  질의 수. `autouse` fixture 는 따로 모아 시험당 고정 비용(ms)을 낸다(사슬 4).
- 시험 앞 시간: 플러그인 적재 → 수집 끝 → 첫 시험 시작 → 첫 본문, 그 사이 시험 DB 만들기.
- 단계 합: setup·call·teardown 합과 모듈별 상위.

결과는 터미널 요약과 JSON(`--probe-out`, 기본 `probe.json`)으로 나온다.
JSON 은 사슬 PR 의 전·후 표를 채우는 근거다.
"""

from __future__ import annotations

import json
import re
import time
from collections import defaultdict
from collections.abc import Callable, Generator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

_T0 = time.perf_counter()
_W0 = time.time()

_NUMBER = re.compile(r"\b\d+\b")
_STRING = re.compile(r"'(?:[^']|'')*'")
_SPACE = re.compile(r"\s+")


def shape(sql: str) -> str:
    """질의의 모양 — 숫자·문자열 값을 지우고 160자로 자른다(같은 모양끼리 센다)."""
    text = _STRING.sub("'S'", sql)
    text = _NUMBER.sub("N", text)
    return _SPACE.sub(" ", text).strip()[:160]


def kind_of(sql: str) -> str:
    head = sql.lstrip()[:12].split(None, 1)
    return head[0].upper().rstrip("(") if head else "?"


@dataclass
class Bucket:
    n: int = 0
    seconds: float = 0.0

    def add(self, seconds: float) -> None:
        self.n += 1
        self.seconds += seconds

    def dump(self) -> dict[str, float]:
        return {"n": self.n, "seconds": round(self.seconds, 4)}


@dataclass
class FixtureStat:
    scope: str
    autouse: bool = False
    calls: int = 0
    setup_s: float = 0.0
    teardown_s: float = 0.0
    setup_queries: int = 0
    teardown_queries: int = 0


@dataclass
class Frame:
    key: str
    kind: str  # setup | teardown
    started: float
    child: float = 0.0
    queries: int = 0


@dataclass
class ModuleStat:
    tests: int = 0
    setup_s: float = 0.0
    call_s: float = 0.0
    teardown_s: float = 0.0
    queries: int = 0
    query_s: float = 0.0


@dataclass
class State:
    phase: str = "none"
    nodeid: str = ""
    stack: list[Frame] = field(default_factory=list)
    by_kind: dict[str, Bucket] = field(default_factory=lambda: defaultdict(Bucket))
    by_phase: dict[str, Bucket] = field(default_factory=lambda: defaultdict(Bucket))
    by_shape: dict[str, Bucket] = field(default_factory=lambda: defaultdict(Bucket))
    by_test: dict[str, Bucket] = field(default_factory=lambda: defaultdict(Bucket))
    fixtures: dict[str, FixtureStat] = field(default_factory=dict)
    modules: dict[str, ModuleStat] = field(default_factory=lambda: defaultdict(ModuleStat))
    phase_seconds: dict[str, float] = field(
        default_factory=lambda: {"setup": 0.0, "call": 0.0, "teardown": 0.0}
    )
    marks: dict[str, float] = field(default_factory=dict)
    installed: bool = False
    tests: int = 0


STATE = State()
_PLUGIN_NAME = "kit-probe"


def _wrapper(
    execute: Callable[[str, Any, bool, dict[str, Any]], Any],
    sql: str,
    params: Any,
    many: bool,
    context: dict[str, Any],
) -> Any:
    started = time.perf_counter()
    try:
        return execute(sql, params, many, context)
    finally:
        seconds = time.perf_counter() - started
        s = STATE
        s.by_kind[kind_of(sql)].add(seconds)
        s.by_phase[s.phase].add(seconds)
        s.by_shape[shape(sql)].add(seconds)
        if s.nodeid:
            s.by_test[s.nodeid].add(seconds)
            s.modules[s.nodeid.split("::", 1)[0]].queries += 1
            s.modules[s.nodeid.split("::", 1)[0]].query_s += seconds
        if s.stack:
            s.stack[-1].queries += 1


def _install() -> None:
    if STATE.installed:
        return
    from django.db import connections

    connections["default"].execute_wrappers.append(_wrapper)
    STATE.installed = True


def _enter(key: str, kind: str) -> None:
    STATE.stack.append(Frame(key=key, kind=kind, started=time.perf_counter()))


def _leave(scope: str, autouse: bool = False) -> None:
    frame = STATE.stack.pop()
    total = time.perf_counter() - frame.started
    own = total - frame.child
    if STATE.stack:
        STATE.stack[-1].child += total
    stat = STATE.fixtures.setdefault(frame.key, FixtureStat(scope=scope))
    stat.autouse = stat.autouse or autouse
    if frame.kind == "setup":
        stat.calls += 1
        stat.setup_s += own
        stat.setup_queries += frame.queries
    else:
        stat.teardown_s += own
        stat.teardown_queries += frame.queries


def _patch_finish() -> None:
    from _pytest.fixtures import FixtureDef

    original = FixtureDef.finish

    def finish(self: Any, request: Any) -> None:
        key = f"{self.argname}"
        _enter(key, "teardown")
        try:
            original(self, request)
        finally:
            _leave(str(self.scope), bool(getattr(self, "_autouse", False)))

    FixtureDef.finish = finish  # type: ignore[method-assign]
    _ORIGINALS.append((FixtureDef, "finish", original))


_ORIGINALS: list[tuple[Any, str, Any]] = []


def pytest_addoption(parser: pytest.Parser) -> None:
    group = parser.getgroup("probe", "시험 시간 계측(로컬 전용)")
    group.addoption("--probe-out", default="probe.json", help="JSON 결과 경로")
    group.addoption("--probe-top", type=int, default=12, help="요약의 상위 N")


def pytest_configure(config: pytest.Config) -> None:
    STATE.marks["configure"] = time.perf_counter() - _T0
    _patch_finish()


def pytest_unconfigure(config: pytest.Config) -> None:
    for owner, name, original in _ORIGINALS:
        setattr(owner, name, original)
    _ORIGINALS.clear()


def pytest_collection_finish(session: pytest.Session) -> None:
    STATE.marks["collected"] = time.perf_counter() - _T0


@pytest.hookimpl(wrapper=True)
def pytest_fixture_setup(fixturedef: Any, request: Any) -> Generator[None, Any, Any]:
    _enter(fixturedef.argname, "setup")
    try:
        return (yield)
    finally:
        _leave(str(fixturedef.scope), bool(getattr(fixturedef, "_autouse", False)))


@pytest.hookimpl(wrapper=True)
def pytest_runtest_setup(item: pytest.Item) -> Generator[None, None, None]:
    if "first_test" not in STATE.marks:
        STATE.marks["first_test"] = time.perf_counter() - _T0
    STATE.phase, STATE.nodeid = "setup", item.nodeid
    try:
        return (yield)
    finally:
        _install()  # DB 연결이 만들어진 뒤부터(시험 DB 만들기 질의는 재지 않는다).
        STATE.phase = "none"


@pytest.hookimpl(wrapper=True)
def pytest_runtest_call(item: pytest.Item) -> Generator[None, None, None]:
    STATE.marks.setdefault("first_call", time.perf_counter() - _T0)
    STATE.phase, STATE.nodeid = "call", item.nodeid
    try:
        return (yield)
    finally:
        STATE.phase = "none"


@pytest.hookimpl(wrapper=True)
def pytest_runtest_teardown(item: pytest.Item, nextitem: pytest.Item | None) -> Generator[None]:
    STATE.phase, STATE.nodeid = "teardown", item.nodeid
    try:
        return (yield)
    finally:
        STATE.phase, STATE.nodeid = "none", ""


def pytest_runtest_logreport(report: pytest.TestReport) -> None:
    STATE.phase_seconds[report.when or "call"] += report.duration
    module = STATE.modules[report.nodeid.split("::", 1)[0]]
    if report.when == "setup":
        module.tests += 1
        module.setup_s += report.duration
        STATE.tests += 1
    elif report.when == "call":
        module.call_s += report.duration
    elif report.when == "teardown":
        module.teardown_s += report.duration


def _fixed_cost() -> dict[str, Any]:
    """함수 범위 autouse fixture 의 시험당 고정 비용(ms)."""
    rows: list[dict[str, Any]] = []
    for name, stat in STATE.fixtures.items():
        if not stat.autouse or "function" not in stat.scope.lower() or not stat.calls:
            continue
        per = (stat.setup_s + stat.teardown_s) / stat.calls * 1000
        rows.append(
            {
                "fixture": name,
                "calls": stat.calls,
                "ms_per_test": round(per, 4),
                "total_s": round(stat.setup_s + stat.teardown_s, 3),
                "queries": stat.setup_queries + stat.teardown_queries,
            }
        )
    rows.sort(key=lambda r: -r["total_s"])
    return {"total_s": round(sum(r["total_s"] for r in rows), 3), "fixtures": rows}


def result(top: int) -> dict[str, Any]:
    s = STATE
    queries = sum(b.n for b in s.by_kind.values())
    execute_s = sum(b.seconds for b in s.by_kind.values())
    fixtures = sorted(s.fixtures.items(), key=lambda kv: -(kv[1].setup_s + kv[1].teardown_s))
    db_setup = s.fixtures.get("django_db_setup")
    return {
        "tests": s.tests,
        "queries": {
            "n": queries,
            "execute_s": round(execute_s, 3),
            "by_kind": {k: v.dump() for k, v in sorted(s.by_kind.items(), key=lambda kv: -kv[1].n)},
            "by_phase": {k: v.dump() for k, v in s.by_phase.items()},
            "top_shapes": [
                {"shape": k, **v.dump()}
                for k, v in sorted(s.by_shape.items(), key=lambda kv: -kv[1].n)[:top]
            ],
            "top_tests": [
                {"test": k, **v.dump()}
                for k, v in sorted(s.by_test.items(), key=lambda kv: -kv[1].n)[:top]
            ],
        },
        "phases_s": {k: round(v, 3) for k, v in s.phase_seconds.items()},
        "before_tests_s": {
            "configure": round(s.marks.get("configure", 0.0), 3),
            "collected": round(s.marks.get("collected", 0.0), 3),
            "first_test": round(s.marks.get("first_test", 0.0), 3),
            "first_call": round(s.marks.get("first_call", 0.0), 3),
            "django_db_setup": round(db_setup.setup_s, 3) if db_setup else 0.0,
        },
        "fixed_cost": _fixed_cost(),
        "fixtures": [
            {
                "fixture": name,
                "scope": stat.scope,
                "calls": stat.calls,
                "setup_s": round(stat.setup_s, 3),
                "teardown_s": round(stat.teardown_s, 3),
                "queries": stat.setup_queries + stat.teardown_queries,
            }
            for name, stat in fixtures[:top]
        ],
        "modules": [
            {
                "module": name,
                "tests": m.tests,
                "setup_s": round(m.setup_s, 3),
                "call_s": round(m.call_s, 3),
                "teardown_s": round(m.teardown_s, 3),
                "queries": m.queries,
            }
            for name, m in sorted(
                s.modules.items(), key=lambda kv: -(kv[1].setup_s + kv[1].call_s + kv[1].teardown_s)
            )[:top]
        ],
    }


def pytest_terminal_summary(terminalreporter: Any, config: pytest.Config) -> None:
    top = int(config.getoption("--probe-top"))
    data = result(top)
    out = Path(str(config.getoption("--probe-out")))
    out.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    write = terminalreporter.write_line
    q = data["queries"]
    ph = data["phases_s"]
    pre = data["before_tests_s"]
    fixed = data["fixed_cost"]
    write("")
    write(f"== 계측(pytest_probe) — 시험 {data['tests']}건, JSON {out}")
    write(
        f"단계 합: setup {ph['setup']:.1f}s · call {ph['call']:.1f}s · "
        f"teardown {ph['teardown']:.1f}s"
    )
    write(
        f"시험 앞: 적재 {pre['configure']:.1f}s · 수집 끝 {pre['collected']:.1f}s · "
        f"첫 시험 {pre['first_test']:.1f}s · 첫 본문 {pre['first_call']:.1f}s "
        f"(시험 DB 만들기 {pre['django_db_setup']:.1f}s)"
    )
    write(f"질의: {q['n']}건 · DB execute {q['execute_s']:.1f}s")
    write("  종류: " + " · ".join(f"{k} {v['n']}" for k, v in list(q["by_kind"].items())[:8]))
    write(f"시험당 상시 고정 비용(autouse·함수 범위) 합 {fixed['total_s']:.2f}s")
    for row in fixed["fixtures"][:top]:
        write(
            f"  {row['ms_per_test']:7.3f}ms/시험 · 합 {row['total_s']:6.2f}s · "
            f"질의 {row['queries']:6d}  {row['fixture']}"
        )
    write("fixture 별 자기 몫(setup+teardown) 상위")
    for row in data["fixtures"]:
        write(
            f"  {row['setup_s'] + row['teardown_s']:7.2f}s (setup {row['setup_s']:.2f} · "
            f"teardown {row['teardown_s']:.2f}) ×{row['calls']} · 질의 {row['queries']}  "
            f"{row['fixture']}[{row['scope']}]"
        )
    write("질의 모양 상위(건수)")
    for row in q["top_shapes"][:top]:
        write(f"  {row['n']:7d}건 {row['seconds']:6.2f}s  {row['shape']}")
    write("모듈별 시간 상위")
    for row in data["modules"]:
        total = row["setup_s"] + row["call_s"] + row["teardown_s"]
        write(
            f"  {total:6.2f}s (setup {row['setup_s']:.2f} · call {row['call_s']:.2f} · "
            f"teardown {row['teardown_s']:.2f}) 시험 {row['tests']} · 질의 {row['queries']}  "
            f"{row['module']}"
        )
