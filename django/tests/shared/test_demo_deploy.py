"""공개 데모 배포 — production 승격(fast-forward 만)과 워크플로·compose 의 배선."""

import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
PROMOTE = ROOT / "tools/promote.sh"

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
    assert "packages: write" in _job(text, "image") and "contents: write" not in _job(text, "image")
    assert "contents: write" in _job(text, "promote") and "packages" not in _job(text, "promote")
    assert "packages: write" in _job(text, "latest") and "contents: write" not in _job(
        text, "latest"
    )
    # 이미지·승격이 모두 초록이어야 production 이 옮겨 간다. 강제 push 는 없다.
    assert "needs: [check, image]" in _job(text, "promote")
    assert "--force" not in text and "push -f" not in text
    # main push 는 이 워크플로가 PR 검사를 불러 돈다 — pr-check.yml 이 따로 돌면 서로 취소한다.
    assert "workflow_call:" in (ROOT / ".github/workflows/pr-check.yml").read_text(encoding="utf-8")
    assert not re.search(
        r"^  push:", (ROOT / ".github/workflows/pr-check.yml").read_text(encoding="utf-8"), re.M
    )


def test_demo_compose_pulls_the_image_and_opens_only_loopback() -> None:
    text = (ROOT / "ops/django/compose.demo.yml").read_text(encoding="utf-8")

    assert "build: !reset null" in text
    assert re.findall(r'^\s+- "(.+)"$', text, re.M) == ["127.0.0.1:${KIT_DEMO_PORT:-18700}:8000"]
    assert "profiles: [proxy]" in text  # 앞단 프록시가 TLS 를 맡는다 — caddy 는 올리지 않는다
