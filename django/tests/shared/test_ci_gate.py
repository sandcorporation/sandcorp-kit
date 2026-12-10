"""`tools/ci_gate.py` — PR 검사 계획(초안 가벼움 / ready 전체)과 필수 검사 `pr-check` 판정."""

import importlib.util
import json
import re
import subprocess
import sys
from collections.abc import Callable, Iterator, Mapping
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).resolve().parents[3]
WORKFLOW = ROOT / ".github/workflows/pr-check.yml"


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("ci_gate", ROOT / "tools/ci_gate.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclass 가 모듈을 찾는다
    spec.loader.exec_module(module)
    return module


ci_gate = _load()
ALL_GREEN = dict.fromkeys(ci_gate.JOBS, "success")


@pytest.fixture(scope="module", autouse=True)
def repo_graphs_once() -> Iterator[None]:
    """실제 저장소의 그래프(모듈·데모·시험 파일 import)는 모듈마다 한 번만 훑는다.

    시험마다 저장소 전체를 다시 훑으면(파일 수만큼 stat·glob) 모듈이 늘수록 본문 CPU 가 자란다.
    첫 훑기 비용도 시험 본문이 아니라 이 setup 에서 치른다.
    임시 트리(`root != ROOT`)는 그대로 훑는다.
    """
    patch = pytest.MonkeyPatch()
    for name in ("module_graph", "example_graph", "tests_graph"):
        real = getattr(ci_gate, name)
        memo: dict[str, Mapping[str, frozenset[str]]] = {}

        def cached(
            root: Path = ROOT,
            _real: Callable[[Path], Mapping[str, frozenset[str]]] = real,
            _memo: dict[str, Mapping[str, frozenset[str]]] = memo,
        ) -> Mapping[str, frozenset[str]]:
            if root != ROOT:
                return _real(root)
            if "r" not in _memo:
                _memo["r"] = _real(root)
            return _memo["r"]

        patch.setattr(ci_gate, name, cached)
        cached()  # 훑기 비용을 setup 에서
    yield
    patch.undo()


@pytest.mark.parametrize(
    ("event", "draft"),
    [("pull_request", False), ("push", False), ("workflow_dispatch", False)],
)
def test_ready_pr_main_push_and_dispatch_run_full_matrix(event: str, draft: bool) -> None:
    p = ci_gate.plan(event, draft, [])
    out = p.outputs()

    assert p.mode == "full"
    assert set(p.selected) == set(ci_gate.JOBS)
    assert [r["db"] for r in json.loads(out["postgres"])] == ["15", "16", "17"]
    assert [r["db"] for r in json.loads(out["mysql"])] == ["8.0", "8.4"]
    assert len(json.loads(out["extras"])) == 7
    assert out["web"] == out["vendor"] == out["ops"] == out["demo"] == "true"


def test_draft_runs_light_cells_only() -> None:
    p = ci_gate.plan("pull_request", True, ["django/src/sandcorp_kit/core/models.py"])
    out = p.outputs()

    assert p.mode == "light"
    assert set(p.selected) == {"plan", "postgres", "mysql", "extras", "ui", "nodb"}
    [cell] = json.loads(out["postgres"])
    assert cell.pop("image").startswith("mirror.gcr.io/library/postgres:16@sha256:")
    assert cell == {
        "python": "3.13",
        "django": "6.0",
        "group": "django60",
        "db": "16",
        "scope": "db",
    }
    assert [r["db"] for r in json.loads(out["mysql"])] == ["8.4"]
    assert json.loads(out["extras"]) == [{"combo": "none", "extras": ""}]
    assert out["web"] == out["vendor"] == out["ops"] == out["demo"] == "false"


@pytest.mark.parametrize(
    ("path", "jobs"),
    [
        ("ui/src/Button.tsx", {"web"}),
        ("ui/visual/baseline/booking-list.png", {"web"}),
        ("django/example/web/app/page.tsx", {"web", "demo"}),
        ("ui/package.json", {"web", "vendor"}),
        ("ui/pnpm-lock.yaml", {"web", "vendor"}),
        ("django/example/web/package-lock.json", {"web", "vendor", "demo"}),
        ("tools/vendor/Dockerfile", {"vendor", "ops", "demo"}),
        ("tools/kit_vendor.py", {"vendor", "ops", "demo"}),
        ("ops/backup.sh", {"ops"}),
        ("ops/django/compose.yml", {"ops", "demo"}),
        ("django/src/sandcorp_kit/core/watchdog.py", {"ops"}),
        ("tools/vendor-check.sh", {"vendor"}),
        ("django/pyproject.toml", {"vendor"}),
        ("django/uv.lock", {"vendor"}),
        (".github/workflows/pr-check.yml", {"vendor", "ops", "demo"}),
        ("django/example/booking/models.py", set()),
        ("django/example/public/views.py", {"demo"}),
        ("django/example/booking/management/commands/demo_seed.py", {"demo"}),
        ("tools/check_tenancy.py", set()),
        ("docs/notes.md", set()),
    ],
)
def test_draft_path_jobs(path: str, jobs: set[str]) -> None:
    p = ci_gate.plan("pull_request", True, [path])

    assert set(p.selected) - {"plan", "postgres", "mysql", "extras", "ui", "nodb"} == jobs


@pytest.mark.parametrize("draft", [False, True])
def test_docs_only_pr_skips_heavy_jobs(draft: bool) -> None:
    p = ci_gate.plan("pull_request", draft, ["docs/notes.md", "NOTES.md", "docs/a/b.md"])
    out = p.outputs()

    assert p.mode == "docs"
    assert p.selected == ("plan",)
    assert out["web"] == out["vendor"] == out["ops"] == out["demo"] == "false"
    assert [json.loads(out[k]) for k in ("postgres", "mysql", "extras")] == [[], [], []]
    skipped = {**ALL_GREEN, **{j: "skipped" for j in ci_gate.JOBS if j != "plan"}}
    assert ci_gate.verdict("docs", p.selected, skipped) == []
    assert ci_gate.verdict("docs", p.selected, {**skipped, "plan": "failure"}) == ["plan: failure"]


@pytest.mark.parametrize("draft", [False, True])
def test_docs_plus_code_is_not_docs(draft: bool) -> None:
    p = ci_gate.plan("pull_request", draft, ["docs/notes.md", "django/example/booking/models.py"])

    assert p.mode == ("light" if draft else "full")


@pytest.mark.parametrize(
    "path",
    [
        "README.md",
        "spec/events.md",
        "spec/modules/core.md",
        "spec/vectors/auth/cimd/claude-ai.json",
        "tools/vendor/LICENSE.md",
        "django/CHANGELOG.md",
        "ui/LICENSE.md",
        "ops/HANDOVER.md",
    ],
)
def test_docs_read_by_checks_are_not_docs(path: str) -> None:
    assert ci_gate.plan("pull_request", False, ["docs/notes.md", path]).mode == "full"
    assert ci_gate.plan("pull_request", False, [path]).mode == "full"


@pytest.mark.parametrize("event", ["push", "workflow_dispatch"])
def test_docs_paths_on_push_and_dispatch_stay_full(event: str) -> None:
    assert ci_gate.plan(event, False, ["docs/notes.md"]).mode == "full"


def test_empty_change_list_is_not_docs() -> None:
    assert ci_gate.plan("pull_request", False, []).mode == "full"


DESIGN = "docs/" + "design.md"


@pytest.mark.parametrize("draft", [False, True])
def test_design_only_is_docs_with_the_design_contract_job(draft: bool) -> None:
    p = ci_gate.plan("pull_request", draft, [DESIGN])

    assert (p.mode, p.selected) == ("docs", ("plan", "design-contract"))
    assert p.outputs()["design-contract"] == "true"
    assert p.outputs()["postgres"] == "[]"


def test_other_docs_are_docs_without_the_design_contract_job() -> None:
    p = ci_gate.plan("pull_request", False, ["docs/probe.md"])

    assert (p.mode, p.selected) == ("docs", ("plan",))
    assert p.outputs()["design-contract"] == "false"


def test_design_with_other_docs_still_runs_the_design_contract_job() -> None:
    p = ci_gate.plan("pull_request", False, ["docs/probe.md", DESIGN])

    assert (p.mode, p.selected) == ("docs", ("plan", "design-contract"))


def test_design_with_code_is_full() -> None:
    p = ci_gate.plan("pull_request", False, [DESIGN, "django/src/sandcorp_kit/core/x.py"])

    assert p.mode == "full"
    assert "design-contract" in p.selected


def test_docs_verdict_requires_the_selected_design_contract_job() -> None:
    sel = ["plan", "design-contract"]
    skipped = {j: "skipped" for j in ci_gate.JOBS}
    ok = {**skipped, "plan": "success", "design-contract": "success"}

    assert ci_gate.verdict("docs", sel, ok) == []
    assert ci_gate.verdict("docs", sel, {**ok, "design-contract": "failure"}) != []
    assert ci_gate.verdict("docs", sel, {**ok, "design-contract": "skipped"}) != []
    # 고르지 않았으면 건너뜀 허용
    assert ci_gate.verdict("docs", ["plan"], ok | {"design-contract": "skipped"}) == []


def test_full_verdict_requires_the_design_contract_job() -> None:
    assert ci_gate.verdict("full", ci_gate.JOBS, {**ALL_GREEN, "design-contract": "skipped"}) != []


def test_workflow_design_contract_runs_one_test_without_db_or_browser() -> None:
    text = WORKFLOW.read_text(encoding="utf-8")
    block = text.split("\n  design-contract:\n", 1)[1].split("\n  # ", 1)[0]

    assert "needs.plan.outputs.design-contract == 'true'" in block
    assert "pytest tests/shared/test_kit_vendor.py -k design_section_9" in block
    assert "services:" not in block
    assert "playwright" not in block.lower()
    assert "timeout-minutes: 10" in block


def test_workflow_gates_heavy_jobs_on_docs_mode() -> None:
    text = WORKFLOW.read_text(encoding="utf-8")

    for job in ("postgres", "mysql", "extras", "ui", "nodb"):
        block = text.split(f"\n  {job}:\n", 1)[1].split("\n    name:", 1)[0]
        assert "needs.plan.outputs.mode != 'docs'" in block


def test_light_allows_skipped_outside_plan() -> None:
    results = {
        **ALL_GREEN,
        "web": "skipped",
        "vendor": "skipped",
        "ops": "skipped",
        "demo": "skipped",
    }

    assert (
        ci_gate.verdict("light", ["plan", "postgres", "mysql", "extras", "ui", "nodb"], results)
        == []
    )


def test_light_requires_path_job_it_selected() -> None:
    results = {
        **ALL_GREEN,
        "web": "skipped",
        "vendor": "skipped",
        "ops": "skipped",
        "demo": "skipped",
    }
    selected = ["plan", "postgres", "mysql", "extras", "ui", "nodb", "web"]

    assert ci_gate.verdict("light", selected, results) == ["web: skipped"]


@pytest.mark.parametrize("bad", ["failure", "cancelled"])
def test_light_fails_on_failure(bad: str) -> None:
    results = {**ALL_GREEN, "web": bad}

    assert ci_gate.verdict("light", ["plan", "postgres", "mysql", "extras", "ui", "nodb"], results)


def test_full_green_only_when_every_job_succeeds() -> None:
    assert ci_gate.verdict("full", ci_gate.JOBS, ALL_GREEN) == []


def test_full_refuses_skipped() -> None:
    results = {**ALL_GREEN, "vendor": "skipped"}

    assert ci_gate.verdict("full", ci_gate.JOBS, results) == ["vendor: skipped"]


def test_full_refuses_light_plan_and_missing_results() -> None:
    results = {k: v for k, v in ALL_GREEN.items() if k != "ui"}

    errors = ci_gate.verdict("full", ["plan", "postgres"], results)

    assert "ui: 결과 없음" in errors
    assert "web: 계획에 없음" in errors


def test_cli_exit_codes() -> None:
    script = str(ROOT / "tools/ci_gate.py")
    light = ",".join(["plan", "postgres", "mysql", "extras", "ui", "nodb"])
    args = [f"{k}={'skipped' if k in ('web', 'vendor') else 'success'}" for k in ci_gate.JOBS]

    def run(mode: str) -> int:
        cmd = [sys.executable, script, "verdict", "--mode", mode, "--selected", light, *args]
        return subprocess.run(cmd, capture_output=True, check=False).returncode

    assert run("light") == 0
    assert run("full") == 1


def test_workflow_gate_waits_for_every_planned_job() -> None:
    text = WORKFLOW.read_text(encoding="utf-8")
    needs = re.search(r"pr-check:\n(?:    .*\n)*?    needs: \[(.*)\]", text)

    assert needs is not None
    assert [s.strip() for s in needs.group(1).split(",")] == list(ci_gate.JOBS)
    for job in ci_gate.JOBS:
        assert f'{job}="$' in text


def _plan_step() -> str:
    """`plan` 작업의 `id: plan` 단계 본문(다음 단계 `      - ` 앞까지)."""
    text = WORKFLOW.read_text(encoding="utf-8")
    match = re.search(r"      - id: plan\n((?:        .*\n|\n)+)", text)
    assert match is not None
    return match.group(1)


def test_workflow_plan_step_gets_event_and_draft_env() -> None:
    """초안 PR 이 전체 행렬을 돌던 까닭: 두 값이 plan 이 아닌 다음 단계로 넘어가 있었다."""
    step = _plan_step()

    assert "EVENT_NAME: ${{ github.event_name }}" in step
    assert "DRAFT: ${{ github.event.pull_request.draft }}" in step
    assert "tools/ci_gate.py plan" in step


def test_workflow_timeout_check_is_its_own_step() -> None:
    text = WORKFLOW.read_text(encoding="utf-8")

    assert "check_timeouts" not in _plan_step()
    assert "      - run: python3 tools/check_timeouts.py\n" in text


def test_workflow_node_modules_cache_key_tracks_ui_sources() -> None:
    """install-links=true 라 node_modules 의 ui 는 ui/ 복사본 — 키가 ui/ 를 봐야 한다."""
    text = WORKFLOW.read_text(encoding="utf-8")
    match = re.search(r"key: (web-nm-node22-.*)\n", text)

    assert match is not None
    assert "hashFiles('ui/**'" in match.group(1)
    assert "package-lock.json" in match.group(1)


def test_workflow_mypy_cache_key_is_not_per_commit() -> None:
    text = WORKFLOW.read_text(encoding="utf-8")
    keys = re.findall(r"key: (mypy-.*)\n", text)

    assert len(keys) == 4
    assert all("github.sha" not in key and "uv.lock" in key for key in keys)


def test_workflow_container_start_output_is_kept() -> None:
    text = WORKFLOW.read_text(encoding="utf-8")

    assert ">/dev/null 2>&1 &)" not in text
    assert text.count('>"$RUNNER_TEMP/ci-db.log" 2>&1 &)') == 2


def test_workflow_web_runs_the_browser_on_the_runner_with_pinned_fonts() -> None:
    """Playwright 이미지 받기를 없앴다(#161) — 브라우저는 러너, 글꼴은 그 이미지와 같은 판."""
    text = WORKFLOW.read_text(encoding="utf-8")

    assert "mcr.microsoft.com/playwright" not in text.split("\n  vendor:")[0]
    assert "PW_TEST_CONNECT_WS_ENDPOINT" not in text
    assert "npx playwright install --only-shell chromium" in text
    assert "tools/pw-fonts.sh ~/.cache/kit-pw-fonts" in text
    assert 'echo "FONTCONFIG_FILE=' in text
    # pnpm 저장소·브라우저·글꼴 캐시는 한 항목이다(캐시 단계마다 3~4초) — 키에 셋의 근거가 다 든다.
    assert "~/.cache/ms-playwright" in text and "~/.cache/kit-pw-fonts" in text
    for source in (
        "ui/pnpm-lock.yaml",
        "django/example/web/package-lock.json",
        "tools/pw-fonts.sh",
    ):
        assert f"'{source}'" in text.split("key: web-tools-")[1].split("\n")[0]


def test_workflow_db_cells_use_a_socket_and_stop_before_the_job_limit() -> None:
    """DB 칸은 유닉스 소켓으로 붙고, 시험 마감(KIT_TEST_DEADLINE)은 작업 한도보다 앞이다."""
    text = WORKFLOW.read_text(encoding="utf-8")

    # 마감은 칸의 한도(분 × 60) - 20초 — 한도 10분(대표 결정 12-05).
    # 마감 초는 env KIT_DEADLINE_SECS 한 곳(580) — tools/check_timeouts.py 가 한도와 대조한다.
    postgres = text[text.index("\n  postgres:") : text.index("\n  mysql:")]
    assert "    timeout-minutes: 10\n" in postgres
    assert (
        'echo "KIT_TEST_DEADLINE=$(( $(date +%s) + KIT_DEADLINE_SECS ))" >> "$GITHUB_ENV"'
        in postgres
    )
    # MySQL 칸도 같다: 한도 10분, 마감 580초.
    mysql = text[text.index("\n  mysql:") : text.index("\n  extras:")]
    assert "    timeout-minutes: 10\n" in mysql
    assert (
        'echo "KIT_TEST_DEADLINE=$(( $(date +%s) + KIT_DEADLINE_SECS ))" >> "$GITHUB_ENV"' in mysql
    )
    assert '-v "$RUNNER_TEMP/dbsock:/var/run/postgresql"' in text
    assert '-v "$RUNNER_TEMP/dbsock:/var/run/mysqld"' in text
    assert text.count('echo "DB_HOST=$RUNNER_TEMP/dbsock') == 2
    assert text.count("KIT_TEST_WAIT_DB: 127.0.0.1:${{ env.DB_PORT }}") == 2
    assert "DB 준비 기다리기" not in text
    # 문서 렌더러의 글꼴 부분집합을 HarfBuzz 로(없으면 fontTools — 렌더링마다 0.5초).
    assert text.count("libharfbuzz-subset0") >= 2
    # 시험 앞에서 apt 설치를 기다리지 않는다 — conftest 가 렌더러 자식을 띄우는 자리에서 기다린다.
    # MySQL 의 uv sync 가 휠을 빌드할 때만 스크립트를 쓴다.
    assert "      - run: ../tools/ci-wait-apt.sh\n" not in text
    assert text.count("../tools/ci-wait-apt.sh") == 1
    assert text.count("KIT_TEST_APT_STATUS: ${{ runner.temp }}/apt.status") == 3


def test_workflow_runs_only_the_postgresql_16_cell_in_random_order() -> None:
    """무작위 순서(pytest-random-order, 개발 의존성)는 PostgreSQL 16 칸에서만 켠다(#192) — 시드는
    로그 머리에 나온다. 키트의 런타임 의존성·extras 에는 넣지 않는다."""
    text = WORKFLOW.read_text(encoding="utf-8")
    pg = text[text.index("\n  postgres:") : text.index("\n  mysql:")]
    mysql = text[text.index("\n  mysql:") : text.index("\n  extras:")]

    assert "${{ matrix.db == '16' && '--random-order' || '' }}" in pg
    assert "random-order" not in mysql
    pyproject = (ROOT / "django" / "pyproject.toml").read_text(encoding="utf-8")
    dependencies = pyproject.split("[project.optional-dependencies]")[0]
    extras = pyproject.split("[project.optional-dependencies]")[1].split("[dependency-groups]")[0]
    dev = pyproject.split("[dependency-groups]")[1].split("[tool.uv]")[0]
    assert "pytest-random-order" in dev
    assert "pytest-random-order" not in dependencies + extras


def test_workflow_web_skips_ui_install_on_a_node_modules_cache_hit() -> None:
    """node_modules 캐시(키에 `ui/` 내용)가 적중하면 `ui` 설치·빌드·`npm ci` 를 건너뛴다(#192) —
    복사된 `@sandcorp-kit/ui`(빌드 결과 포함)가 그 캐시에 있다."""
    text = WORKFLOW.read_text(encoding="utf-8")
    web = text[text.index("\n  web:") : text.index("\n  vendor:")]

    guarded = web.split('if [ "$NM_HIT" != true ]; then')[1].split("\n          fi")[0]
    assert "pnpm install --frozen-lockfile && pnpm build" in guarded
    assert "npm ci --no-audit --no-fund" in guarded
    assert "pnpm install" not in web.replace(guarded, "")


def test_workflow_web_keeps_the_next_cache_in_the_one_tools_cache() -> None:
    """`.next/cache` 는 따로 복원·저장하지 않고 웹 도구 캐시 한 항목에 든다(#192)."""
    text = WORKFLOW.read_text(encoding="utf-8")
    web = text[text.index("\n  web:") : text.index("\n  vendor:")]

    assert "django/example/web/.next/cache" in web.split("key: web-tools-")[0]
    assert "key: next-" not in web
    # 캐시 단계는 도구 한 항목과 node_modules 의 복원·저장(넷)뿐이다.
    assert web.count("uses: actions/cache/restore@") == 2
    assert web.count("uses: actions/cache/save@") == 2


def test_workflow_web_starts_next_servers_after_the_build_and_playwright_reuses_them() -> None:
    """Next 서버 다섯을 빌드 직후 백그라운드로 띄워 린트·타입 기다림과 겹치고, Playwright 는
    `KIT_E2E_NEXT_UP` 일 때 받는다(포트·타입은 설정과 같다)."""
    text = WORKFLOW.read_text(encoding="utf-8")
    web = text[text.index("\n  web:") : text.index("\n  vendor:")]
    config = (ROOT / "django/example/web/playwright.config.ts").read_text(encoding="utf-8")

    build = web.split("Next 서버 띄우기(빌드 끝나면)")[1].split("검사 결과·Django·Next")[0]
    assert 'setsid npx next start -p "$port"' in build and "port=3101" in build
    for theme in ("t1-classic", "t2-minimal", "t3-dark", "t4-dense", "t5-mobile"):
        assert theme in build
        assert f'"{theme}"' in config  # 설정의 타입 순서(포트 = 3101 + 순번)와 같다
    assert web.count('KIT_E2E_NEXT_UP: "1"') == 2  # 시나리오 시험·공개 모드 시험
    # 떠 있는 서버를 받으려면 응답할 때까지 먼저 기다린다 — 다섯 포트와 공개 모드 3201(sleep 없이).
    ready = web[
        web.index("검사 결과·Django·Next 준비 기다리기") : web.index("npx playwright test\n")
    ]
    for port in range(3101, 3106):
        assert f"t{port - 3100}-" in ready and f"{port}" in ready
    assert 'curl -sf -o /dev/null "http://localhost:${theme_port#*:}/login"' in ready
    before_public = web[web.index("공개 모드(K33 ④)") :].split("playwright test -c")[0]
    assert "http://localhost:3201/login" in before_public
    assert "sleep 5" not in web and "sleep 2\n" not in web  # 고정 대기는 없다
    assert 'process.env.KIT_E2E_NEXT_UP === "1"' in config
    assert "reuseExistingServer: nextUp" in config
    # 시험용 Django 는 Node 설치보다 먼저 띄우고, 린트·타입·빌드는 브라우저 설치와 겹쳐 시작한다.
    assert web.index("e2e/serve-django.sh") < web.index("actions/setup-node")
    assert web.count("setsid django/example/web/e2e/ci-build.sh") == 2  # 캐시 적중 / 미스
    script = (ROOT / "django/example/web/e2e/ci-build.sh").read_text(encoding="utf-8")
    assert "npm run build" in script and "npm run lint" in script and "build.status" in script
    # 공개 모드의 Next(3201)도 미리 띄우고 그 설정이 받는다. Django 는 같은 포트라 따로 뜬다.
    public = (ROOT / "django/example/web/playwright.public.config.ts").read_text(encoding="utf-8")
    assert "DEMO_PUBLIC=1 KIT_THEME=t1-classic" in build and "next start -p 3201" in build
    assert "const WEB_PORT = 3201" in public and "reuseExistingServer: nextUp" in public


def test_workflow_vendor_caches_the_ui_dist_and_the_third_party_downloads() -> None:
    """묶음 만들기의 큰 두 토막(tsc·레지스트리 왕복)을 캐시한다(#192) — `ui/dist` 는 `ui/` 내용 해시
    키로, 제3자 의존성은 주 단위 키로 받아 두고 묶음 만드는 쪽이 잠금 해시를 확인한다."""
    text = WORKFLOW.read_text(encoding="utf-8")
    vendor = text[text.index("\n  vendor:") : text.index("\n  ops:")]

    assert "key: ui-dist-node22-${{ hashFiles('ui/**'" in vendor
    assert (
        "if: steps.uidist.outputs.cache-hit != 'true'" in vendor
    )  # 적중하면 pnpm 저장소도 안 받는다
    assert (
        "KIT_VENDOR_UI_DIST: ${{ steps.uidist.outputs.cache-hit == 'true' && 'reuse' || '' }}"
        in vendor
    )
    assert "path: ~/.cache/kit-vendor-deps" in vendor
    assert "key: vendor-deps-${{ steps.week.outputs.week }}-" in vendor
    assert 'KIT_VENDOR_DEPS_CACHE="$HOME/.cache/kit-vendor-deps" tools/kit-vendor demo' in vendor
    # 두 모드·두 컨테이너 분리(공개 레지스트리·완전 차단)는 그대로다.
    assert 'tools/vendor-check.sh "$RUNNER_TEMP/demo" online offline' in vendor
    # 이미지는 미리 지었으니 컨테이너 앞에서 다시 짓지 않는다(#241).
    assert 'KIT_VENDOR_IMAGE_READY: "1"' in vendor


def test_the_real_workflow_passes_the_timeout_check() -> None:
    """실제 워크플로가 `tools/check_timeouts.py` 를 통과한다(연쇄 꼴·예외 목록·한도)."""
    spec = importlib.util.spec_from_file_location(
        "check_timeouts_real", ROOT / "tools" / "check_timeouts.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)

    assert module.check_dir(ROOT / ".github" / "workflows") == []


def test_first_failure_cancel_lives_in_follower_jobs_not_in_test_jobs() -> None:
    text = WORKFLOW.read_text(encoding="utf-8")
    tests = (
        "postgres",
        "mysql",
        "extras",
        "ui",
        "nodb",
        "web",
        "vendor",
        "ops",
        "demo",
        "design-contract",
    )

    assert text.count("gh run cancel") == len(tests)
    verdict_needs = text.split("\n  pr-check:\n", 1)[1].split("needs: [", 1)[1].split("]", 1)[0]
    for job in tests:
        block = text.split(f"\n  cancel-on-fail-{job}:\n", 1)[1].split("\n\n", 1)[0]
        assert f"needs: {job}\n" in block
        cond = f"always() && needs.{job}.result == 'failure'"
        assert f"if: {cond} && github.event_name == 'pull_request'" in block
        assert "timeout-minutes: 10" in block
        assert "actions: write" in block
        assert "checkout" not in block
        assert f"cancel-on-fail-{job}" not in verdict_needs
    assert text.count("actions: write") == len(tests)


def test_workflow_matrix_jobs_fail_fast_only_on_pull_requests() -> None:
    text = WORKFLOW.read_text(encoding="utf-8")

    for job in ("postgres", "mysql", "extras"):
        block = text.split(f"\n  {job}:\n", 1)[1].split("\n    env:", 1)[0]
        assert "fail-fast: ${{ github.event_name == 'pull_request' }}" in block
    assert "fail-fast: false" not in text


def test_workflow_caches_are_saved_only_outside_pull_requests() -> None:
    """PR 은 복원만 한다 — 저장은 main push·수동 실행의 몫이다."""
    text = WORKFLOW.read_text(encoding="utf-8")

    assert "uses: actions/cache@" not in text
    steps = text.split("\n      - ")
    saves = [step for step in steps if "uses: actions/cache/save@" in step]
    assert saves
    for step in saves:
        assert "github.event_name != 'pull_request'" in step.split("uses:")[0], step
    uv = [step for step in steps if "uses: astral-sh/setup-uv@" in step]
    assert uv
    for step in uv:
        assert "save-cache: ${{ github.event_name != 'pull_request' }}" in step, step


def test_workflow_blocks_experiment_branches_and_split_tests() -> None:
    text = WORKFLOW.read_text(encoding="utf-8")
    plan = text.split("\n  plan:\n", 1)[1].split("\n  postgres:\n", 1)[0]

    assert "exp/*)" in plan and "exit 1" in plan
    assert "python3 .github/scripts/split-lint.py ." in plan
    assert "runs-on: ubuntu-slim" in plan


def test_workflow_postgresql_cells_restore_a_template_dump_before_tests() -> None:
    text = WORKFLOW.read_text(encoding="utf-8")
    pg = text[text.index("\n  postgres:") : text.index("\n  mysql:")]

    assert 'KIT_TEST_DB_TEMPLATE: "1"' in pg
    assert "key: pgtpl-${{ matrix.db }}-" in pg and "steps.pgtpl.outputs.fp" in pg
    order = ["pgtpl.sh restore ci-db", "uv run --no-sync pytest", "pgtpl.sh save ci-db"]
    assert [pg.index(step) for step in order] == sorted(pg.index(step) for step in order)
    assert "KIT_TEST_DB_TEMPLATE_STATUS: ${{ runner.temp }}/pgtpl.status" in pg


def test_workflow_mysql_cells_load_a_database_dump_before_tests() -> None:
    text = WORKFLOW.read_text(encoding="utf-8")
    my = text[text.index("\n  mysql:") : text.index("\n  extras:")]

    assert 'KIT_TEST_DB_TEMPLATE: "1"' in my
    assert "key: mytpl-${{ matrix.db }}-" in my and "steps.mytpl.outputs.fp" in my
    order = [
        "mytpl.sh restore ci-db",
        "uv run --no-sync pytest",
        "path: ${{ runner.temp }}/mytpl\n",
    ]
    assert my.index(order[0]) < my.index(order[1]) < my.rindex(order[2])
    assert "KIT_TEST_DB_TEMPLATE_STATUS: ${{ runner.temp }}/mytpl.status" in my
    assert "test_sandcorp_kit" in my  # 싣는 DB 이름 = Django 가 정하는 시험 DB 이름


@pytest.mark.parametrize(
    ("job", "end", "script"), [("postgres", "mysql", "pgtpl.sh"), ("mysql", "extras", "mytpl.sh")]
)
def test_workflow_db_cells_overlap_bytecode_and_build_the_database_ahead(
    job: str, end: str, script: str
) -> None:
    text = WORKFLOW.read_text(encoding="utf-8")
    cell = text[text.index(f"\n  {job}:") : text.index(f"\n  {end}:")]

    order = [
        "uv sync --locked",
        "ci-static.sh bytecode-start",
        f"{script} restore ci-db",
        "ci-static.sh bytecode-wait",
        "ci-static.sh start",
        "uv run --no-sync pytest",
    ]
    assert [cell.index(step) for step in order] == sorted(cell.index(step) for step in order)
    assert "KIT_TEST_DB_BUILD: uv run --no-sync python -W error -m tests.db_template build" in cell


@pytest.mark.parametrize("draft", [True, False])
def test_db_cells_run_only_db_tests_and_the_nodb_job_runs_the_rest(draft: bool) -> None:
    """DB 칸은 DB 에 닿는 시험만 돈다(`--kit-scope db`). 닿지 않는 시험은 `nodb` 잡이 한 번 돌며,
    그 잡은 초안(가벼운 행렬)에서도 계획에 든다 — 시험이 빠지지 않게."""
    plan = ci_gate.plan("pull_request", draft, ["django/src/sandcorp_kit/sheets/a.py"])
    out = plan.outputs()
    cells = [*json.loads(out["postgres"]), *json.loads(out["mysql"])]

    assert {cell["scope"] for cell in cells} == {"db"}
    assert "nodb" in plan.selected
    text = WORKFLOW.read_text(encoding="utf-8")
    block = text.split("\n  nodb:\n", 1)[1].split("\n\n", 1)[0]
    assert "--kit-scope nodb" in block and "services:" not in block


def test_every_db_cell_passes_its_scope_to_pytest() -> None:
    text = WORKFLOW.read_text(encoding="utf-8")

    assert text.count("--kit-scope ${{ matrix.scope }}") == 2
    assert text.count(" --kit-scope nodb -rs") == 1
