"""공개 데모 배포 — production 승격(fast-forward 만)과 워크플로·compose 의 배선."""

import os
import re
import shutil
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
    assert "tags: ${{ env.IMAGE }}:${{ github.sha }}" in image and "latest" not in image
    assert 'imagetools create -t "$IMAGE:latest" "$IMAGE:$GITHUB_SHA"' in _job(text, "latest")
    # 납품 묶음의 휠은 묶음을 만드는 기계의 것 — 다른 아키텍처의 의존성 캐시를 받지 않는다.
    assert "vendor-deps-arm64-" in image and "key: vendor-deps-${{" not in image


def test_demo_compose_pulls_the_image_and_binds_one_configurable_address() -> None:
    text = (ROOT / "ops/django/compose.demo.yml").read_text(encoding="utf-8")

    assert "build: !reset null" in text
    assert re.findall(r'^\s+- "(.+)"$', text, re.M) == [
        "${KIT_DEMO_BIND:-127.0.0.1}:${KIT_DEMO_PORT:-18700}:8000"
    ]
    assert "0.0.0.0" not in re.sub(
        r"^\s*#.*$", "", text, flags=re.M
    )  # 모든 인터페이스로 열지 않는다
    assert "profiles: [proxy]" in text  # 앞단 프록시가 TLS 를 맡는다 — caddy 는 올리지 않는다
    # 서비스가 읽는 .env 는 체크아웃이 아니라 배포 폴더의 것(KIT_ENV_FILE).
    assert re.search(r"env_file: !override\n\s+- \$\{KIT_ENV_FILE:\?", text)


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
    # 교체(swap) 뒤의 실패는 모두 2 — 되돌림 성공·실패·되돌릴 앞 이미지 없음.
    after_swap = code[code.index('step "교체"') :]
    assert "exit 1" not in after_swap and after_swap.count("exit 2") == 3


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
        ["bash", str(DEPLOY), "registry.test/app:abc"],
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
    assert re.search(
        r"images: \[\[repo: '[\w.]+/[\w-]+/sandcorp-kit-demo', envVar: 'APP_IMAGE'\]\]", code
    )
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
