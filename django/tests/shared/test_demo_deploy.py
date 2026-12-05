"""공개 데모 배포 — production 승격(fast-forward 만)과 워크플로·compose 의 배선."""

import os
import re
import shutil
import socket
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
PROMOTE = ROOT / "tools/promote.sh"
DEPLOY = ROOT / "ops/django/deploy-demo.sh"

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="git 이 없다")


def _git(cwd: Path, *args: str) -> str:
    done = subprocess.run(
        ["git", "-c", "user.email=t@example.test", "-c", "user.name=t", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
    )
    return done.stdout.strip()


def _commit(repo: Path, name: str) -> str:
    (repo / name).write_text(name, encoding="utf-8")
    _git(repo, "add", name)
    _git(repo, "commit", "-q", "-m", name)
    return _git(repo, "rev-parse", "HEAD")


@pytest.fixture
def repos(tmp_path: Path) -> tuple[Path, Path]:
    """(원격 bare, 작업 복제). main 에 커밋 하나가 있다."""
    remote = tmp_path / "remote.git"
    work = tmp_path / "work"
    _git(tmp_path, "init", "-q", "--bare", "-b", "main", str(remote))
    _git(tmp_path, "clone", "-q", str(remote), str(work))
    _git(work, "checkout", "-q", "-b", "main")
    _commit(work, "a")
    _git(work, "push", "-q", "origin", "main")
    return remote, work


def _promote(work: Path, sha: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", str(PROMOTE), "ff", sha], cwd=work, capture_output=True, text=True, check=False
    )


def _production(remote: Path) -> str:
    return _git(remote, "rev-parse", "--verify", "-q", "refs/heads/production")


def test_promote_creates_then_fast_forwards_production(repos: tuple[Path, Path]) -> None:
    remote, work = repos
    first = _git(work, "rev-parse", "HEAD")
    assert _promote(work, first).returncode == 0
    assert _production(remote) == first

    second = _commit(work, "b")
    _git(work, "push", "-q", "origin", "main")
    assert _promote(work, second).returncode == 0
    assert _production(remote) == second


def test_promote_skips_an_older_commit_without_moving_production(repos: tuple[Path, Path]) -> None:
    remote, work = repos
    first = _git(work, "rev-parse", "HEAD")
    second = _commit(work, "b")
    _git(work, "push", "-q", "origin", "main")
    assert _promote(work, second).returncode == 0

    late = _promote(work, first)

    assert late.returncode == 0 and "건너뜀" in late.stdout
    assert _production(remote) == second


def test_promote_refuses_a_diverged_production(repos: tuple[Path, Path]) -> None:
    remote, work = repos
    base = _git(work, "rev-parse", "HEAD")
    _git(work, "checkout", "-q", "-b", "side")
    stray = _commit(work, "stray")
    _git(work, "push", "-q", "origin", "side:production")
    _git(work, "checkout", "-q", "main")
    ahead = _commit(work, "b")
    _git(work, "push", "-q", "origin", "main")

    done = _promote(work, ahead)

    assert done.returncode == 1 and "갈라졌다" in done.stderr
    assert _production(remote) == stray != base


def test_promote_rejects_a_bad_sha() -> None:
    done = subprocess.run(["bash", str(PROMOTE), "ff", "main"], capture_output=True, text=True)

    assert done.returncode == 2


def _job(text: str, name: str) -> str:
    """최상위 job 하나의 본문."""
    match = re.search(rf"^  {name}:\n((?:    .*\n|\n)+)", text, re.M)
    assert match, name
    return match.group(1)


def test_demo_workflow_gives_each_job_only_the_write_it_needs() -> None:
    text = (ROOT / ".github/workflows/demo.yml").read_text(encoding="utf-8")

    assert "uses: ./.github/workflows/pr-check.yml" in _job(text, "check")
    assert "actions: write" in _job(text, "check")  # 부른 잡의 상한
    image = _job(text, "image-arm64")
    assert "packages: write" in image and "contents: write" not in image
    assert "contents: write" in _job(text, "promote") and "packages" not in _job(text, "promote")
    assert "packages: write" in _job(text, "latest") and "contents: write" not in _job(
        text, "latest"
    )
    # 이미지·승격이 모두 초록이어야 production 이 옮겨 간다. 강제 push 는 없다.
    assert "needs: [check, image-arm64]" in _job(text, "promote")
    assert "needs.image-arm64.result == 'success'" in _job(text, "promote")
    assert "--force" not in text and "push -f" not in text
    # main push 는 이 워크플로가 PR 검사를 불러 돈다 — pr-check.yml 이 따로 돌면 서로 취소한다.
    assert "workflow_call:" in (ROOT / ".github/workflows/pr-check.yml").read_text(encoding="utf-8")
    assert not re.search(
        r"^  push:", (ROOT / ".github/workflows/pr-check.yml").read_text(encoding="utf-8"), re.M
    )


def test_demo_image_is_built_natively_for_arm64_only() -> None:
    text = (ROOT / ".github/workflows/demo.yml").read_text(encoding="utf-8")
    image = _job(text, "image-arm64")

    assert "runs-on: ubuntu-24.04-arm" in image  # 에뮬레이션 없이 네이티브로
    code = re.sub(r"^\s*#.*$", "", text, flags=re.M)
    assert "platforms: linux/arm64" in image and "amd64" not in code
    assert text.count(":buildcache-arm64") == 2  # cache-from·cache-to
    assert ":buildcache," not in text and ":buildcache\n" not in text
    # 태그 규칙: 커밋 sha 로 올리고 latest 는 승격 뒤에만.
    # 앱·화면 이미지는 같은 규칙(행렬 둘)이다 — 둘 다 올라야 promote 로 간다.
    assert "tags: ${{ matrix.image }}:${{ github.sha }}" in image and "latest" not in image
    assert [m for m in re.findall(r"^\s+- name: (\w+)$", image, re.M)] == ["app", "web"]
    assert "ops/django/Dockerfile.web" in image and "fail-fast: false" in image
    latest = _job(text, "latest")
    assert 'for image in "$IMAGE" "$WEB_IMAGE"; do' in latest
    assert 'imagetools create -t "$image:latest" "$image:$GITHUB_SHA"' in latest
    # 납품 묶음의 휠은 묶음을 만드는 기계의 것 — 다른 아키텍처의 의존성 캐시를 받지 않는다.
    assert "vendor-deps-arm64-" in image and "key: vendor-deps-${{" not in image


def test_demo_compose_pulls_the_image_and_binds_one_configurable_address() -> None:
    text = (ROOT / "ops/django/compose.demo.yml").read_text(encoding="utf-8")

    assert "build: !reset null" in text
    assert re.findall(r'^\s+- "(.+)"$', text, re.M) == [
        "${KIT_DEMO_BIND:-127.0.0.1}:${KIT_DEMO_PORT:-18700}:3000"  # 바깥 포트는 화면(web) 하나
    ]
    assert "KIT_WEB_IMAGE" in text and "ports: !reset" not in text
    assert "0.0.0.0" not in re.sub(
        r"^\s*#.*$", "", text, flags=re.M
    )  # 모든 인터페이스로 열지 않는다
    assert "profiles: [proxy]" in text  # 앞단 프록시가 TLS 를 맡는다 — caddy 는 올리지 않는다
    # 서비스가 읽는 .env 는 체크아웃이 아니라 배포 폴더의 것(KIT_ENV_FILE).
    assert re.search(r"env_file: !override\n\s+- \$\{KIT_ENV_FILE:\?", text)


def _code(text: str) -> str:
    """주석을 뺀 본문 — 주석에 적은 설명이 판정에 끼지 않게."""
    return re.sub(r"^\s*#.*$", "", text, flags=re.M)


def test_demo_compose_keeps_the_worker_beat_and_the_daily_reset_on() -> None:
    base = (ROOT / "ops/django/compose.yml").read_text(encoding="utf-8")
    public = (ROOT / "ops/django/compose.public.yml").read_text(encoding="utf-8")
    demo = (ROOT / "ops/django/compose.demo.yml").read_text(encoding="utf-8")

    # 워커는 kit_worker(박동을 쓰고 예약 작업 `demo.public.reset` 을 돈다)이고 겹침이 안 바꾼다.
    assert "command: python manage.py kit_worker" in _job(base, "worker")
    assert "command:" not in _job(public, "worker") + _job(demo, "worker")
    # 공개 모드가 켜져야 초기화 작업이 일한다(`conf.enabled()`) — 워커도 같은 환경을 받는다.
    assert "environment: *public" in _job(public, "worker") and "DEMO_PUBLIC" in public
    # 워커는 자기 박동이 90초 안일 때만 건강하고, 감시는 그것이 건강해진 뒤에 뜬다 —
    # 새 데이터베이스에서 감시가 박동보다 먼저 돌아 「박동이 한 번도 없다」를 알리지 않게.
    assert "WorkerHeartbeat" in _job(base, "worker") and "healthcheck:" in _job(base, "worker")
    assert "worker: {condition: service_healthy}" in _job(base, "watchdog")


def test_worker_healthcheck_passes_only_with_its_own_fresh_beat(
    django_db_setup: None, db: None
) -> None:
    from datetime import timedelta

    from sandcorp_kit.core.clock import now
    from sandcorp_kit.core.models import WorkerHeartbeat

    base = (ROOT / "ops/django/compose.yml").read_text(encoding="utf-8")
    folded = _job(base, "worker").split("- >-\n", 1)[1].split("\n      interval", 1)[0]
    probe = " ".join(line.strip() for line in folded.splitlines())

    def run() -> int:
        with pytest.raises(SystemExit) as done:
            exec(probe, {})  # 컨테이너가 `python -c` 로 돌리는 그 한 줄
        return int(str(done.value.code))

    me = socket.gethostname()
    assert run() == 1  # 박동 없음
    WorkerHeartbeat.objects.create(worker_id=f"other:{1}", at=now())
    assert run() == 1  # 다른 컨테이너의 박동은 세지 않는다
    WorkerHeartbeat.objects.create(worker_id=f"{me}:1", at=now() - timedelta(seconds=120))
    assert run() == 1  # 오래된 박동
    WorkerHeartbeat.objects.filter(worker_id=f"{me}:1").update(at=now())
    assert run() == 0


def test_demo_watchdog_skips_the_backup_check_and_other_services_keep_the_setting() -> None:
    public = (ROOT / "ops/django/compose.public.yml").read_text(encoding="utf-8")
    base = (ROOT / "ops/django/compose.yml").read_text(encoding="utf-8")

    assert 'KIT_BACKUP_STATUS_FILE: ""' in _job(public, "watchdog")
    for service in ("migrate", "app", "worker"):  # `kit_check --deploy` 는 백업 설정을 요구한다
        assert "KIT_BACKUP_STATUS_FILE" not in _job(public, service)
    assert "KIT_BACKUP_STATUS_FILE: /backup/status.json" in base  # 다른 겹침은 그대로


def test_watchdog_without_backup_status_file_reports_no_backup_problem(settings: object) -> None:
    from sandcorp_kit.core import watchdog
    from sandcorp_kit.core.clock import now

    kit = {k: v for k, v in settings.SANDCORP_KIT.items() if k != "BACKUP"}  # type: ignore[attr-defined]
    settings.SANDCORP_KIT = kit  # type: ignore[attr-defined]

    assert watchdog.check_backup(now()) == []


def _script() -> str:
    return DEPLOY.read_text(encoding="utf-8")


def test_deploy_script_reads_env_from_deploy_dir_and_passes_it_to_compose() -> None:
    text = _script()

    assert 'envfile="$envdir/.env"' in text and 'envdir="$(cd "$KIT_DEMO_DIR"' in text
    assert (
        "DEPLOY_DIR" not in text
    )  # 다른 앱이 쓰는 전역 변수 — 읽지 않고 스크립트 폴더로도 떨어지지 않는다
    assert 'docker compose --env-file "$envfile"' in text
    assert '-f "$here/compose.yml"' in text  # compose 파일은 체크아웃의 것
    assert 'export KIT_ENV_FILE="$envfile"' in text
    assert (
        "APP_IMAGE" in text.split("set -euo pipefail")[1]
    )  # Jenkins 라이브러리가 주는 이미지 참조


def test_deploy_script_exit_codes_are_zero_one_and_two() -> None:
    code = _script().split("set -euo pipefail")[1]

    assert sorted(set(re.findall(r"\bexit (\d)\b", code))) == ["0", "1", "2"]
    assert "exit 3" not in code
    # 교체(swap) 뒤의 실패는 모두 2 — 시드 판 맞춤 실패·되돌림 성공·실패·되돌릴 앞 이미지 없음.
    after_swap = code[code.index('step "교체"') :]
    assert "exit 1" not in after_swap and after_swap.count("exit 2") == 4


def test_deploy_script_matches_the_seed_version_once_after_the_swap_and_prints_no_values() -> None:
    code = _script().split("set -euo pipefail")[1]
    swap_ok = code[code.index("if swap; then") : code.index("교체 뒤 헬스 확인 실패")]

    # 교체가 헬스까지 통과한 뒤에만, 한 번, 시드 판이 다를 때만 초기화하는 명령으로.
    assert code.count("demo_reset --if-stale") == 1
    assert "demo_reset --if-stale" in code[: code.index("if swap; then")]  # 함수 안
    assert 'step "시드 판"' in swap_ok and "exit 2" in swap_ok and "exit 0" in swap_ok
    assert swap_ok.index("seed_version") < swap_ok.index("exit 0")
    # 명령 출력은 변수에 받아 두 가지 고정 문구로만 되돌린다(값·경로를 그대로 찍지 않는다).
    body = code[code.index("seed_version() {") : code.index("if swap; then")]
    assert "2>/dev/null" in body and '$out"' in body and 'echo "$out' not in body


def test_deploy_script_judges_health_by_container_healthchecks_not_a_host_address() -> None:
    # Jenkins 실행기는 호스트가 아니라 컨테이너 안에서 돈다 — 그 안의 127.0.0.1 은 호스트가 아니다.
    text = _script()
    code = _code(text).split("set -euo pipefail")[1]

    assert "curl" not in code and "KIT_DEMO_HEALTH" not in text and "wget" not in code
    assert "http://" not in code and "$KIT_DEMO_PORT/" not in code
    # 컨테이너의 healthcheck 상태(app 은 /healthz, worker 는 박동)를 본다. 기다림은 `up --wait`.
    healthy = re.search(r"^healthy\(\) \{\n(.*?)^\}", code, re.M | re.S)
    assert healthy and ".State.Health.Status" in healthy.group(1)
    assert "for service in app worker web" in healthy.group(1)
    # 교체와 되돌림이 같은 swap(= up --wait 뒤 healthy)을 쓴다. 앱이 먼저, 그다음 화면.
    swap = re.search(r"^swap\(\) \{\n(.*?)^\}", code, re.M | re.S)
    assert swap and swap.group(1).count("--wait --wait-timeout") == 2
    assert swap.group(1).rstrip().endswith("&& healthy")
    assert swap.group(1).index("app worker watchdog") < swap.group(1).index(" web")
    assert code.count("if swap; then") == 2
    # app 서비스의 healthcheck 가 컨테이너 안에서 /healthz 를 본다.
    app = _job((ROOT / "ops/django/compose.yml").read_text(encoding="utf-8"), "app")
    assert "127.0.0.1:8000/healthz" in app


def test_deploy_script_failure_output_leaks_no_path_address_or_logs() -> None:
    code = _script().split("set -euo pipefail")[1]
    messages = re.findall(r'echo "([^"]*)"', code)

    assert messages
    assert [
        m for m in messages if re.search(r"\$(here|envdir|envfile|health|0|\{?KIT_DEMO_DIR)", m)
    ] == []
    assert [m for m in messages if re.search(r"\$\{?(KIT_DEMO_BIND|bind)\b", m)] == []
    assert " logs " not in code and "set -x" not in code


def _run_deploy(tmp_path: Path, **env: str) -> subprocess.CompletedProcess[str]:
    base = {"PATH": os.environ["PATH"], "HOME": str(tmp_path)}
    return subprocess.run(
        ["bash", str(DEPLOY), "registry.test/app:abc", "registry.test/web:abc"],
        env={**base, **env},
        capture_output=True,
        text=True,
        check=False,
    )


def test_deploy_script_stops_with_one_before_anything_changes(tmp_path: Path) -> None:
    unset = _run_deploy(tmp_path)  # KIT_DEMO_DIR 없음
    other_app = _run_deploy(tmp_path, DEPLOY_DIR=str(tmp_path))  # 전역 DEPLOY_DIR 은 무시한다
    missing = _run_deploy(tmp_path, KIT_DEMO_DIR=str(tmp_path))
    nowhere = _run_deploy(tmp_path, KIT_DEMO_DIR=str(tmp_path / "없는 폴더"))
    (tmp_path / ".env").write_text("KIT_DEMO_BIND=0.0.0.0\n", encoding="utf-8")
    everywhere = _run_deploy(tmp_path, KIT_DEMO_DIR=str(tmp_path))

    for done in (unset, other_app, missing, nowhere, everywhere):
        assert done.returncode == 1
        assert str(tmp_path) not in done.stdout + done.stderr  # 경로를 찍지 않는다
        assert "0.0.0.0" not in done.stdout + done.stderr  # 환경 값을 찍지 않는다
    assert "KIT_DEMO_DIR 이 비었다" in unset.stderr and "KIT_DEMO_DIR 이 비었다" in other_app.stderr
    assert ".env" in missing.stderr and "모든 인터페이스" in everywhere.stderr


def test_jenkinsfile_deploys_the_demo_from_production_with_its_own_dir_variable() -> None:
    # 이 파일은 납품 소스 묶음에 들어간다 — 레지스트리·조직 이름을 글자로 적지 않고 모양만 본다.
    text = (ROOT / "Jenkinsfile").read_text(encoding="utf-8")
    code = re.sub(r"^\s*//.*$", "", text, flags=re.M)

    assert text.startswith("@Library('sandcorp') _")
    for arg in (
        "name: 'Kit Demo'",
        "deployFrom: 'production'",
        "deployNode: env.DEPLOY_AGENT",
        "composeProject: 'kit-demo'",
        "deployScript: 'ops/django/deploy-demo.sh'",
        "autoRollback: false",
        "timeoutMinutes: 10",
    ):
        assert arg in code
    assert re.search(r"repo: '[\w.]+/[\w-]+/sandcorp-kit-demo', envVar: 'APP_IMAGE'", code)
    assert re.search(r"repo: '[\w.]+/[\w-]+/sandcorp-kit-demo-web', envVar: 'WEB_IMAGE'", code)
    # 이미지 기다림 안내는 이 워크플로(demo.yml)의 실행 목록을 가리킨다.
    assert re.search(
        r"imageWaitHint: 'https://[\w.]+/[\w-]+/sandcorp-kit/actions/workflows/demo\.yml'", code
    )
    # 다른 앱이 쓰는 전역 DEPLOY_DIR 은 쓰지 않고, KIT_DEMO_DIR 이 비면 멈춘다.
    # withEnv 로 감싸지 않는다: 라이브러리가 pipeline 을 여므로 바깥 환경이 sh 단계에 이어진다는
    # 보장이 없다 — 전역 변수를 스크립트가 직접 읽는다.
    assert "DEPLOY_DIR" not in code and "deployDir" not in code and "withEnv" not in code
    assert "if (!env.KIT_DEMO_DIR?.trim())" in code
    assert "error('KIT_DEMO_DIR 이 비었다')" in code
    assert "if (!env.DEPLOY_AGENT?.trim())" in code
    # 파일에는 값이 없다(경로).
    assert not re.search(r"['\"]/\w", code)
