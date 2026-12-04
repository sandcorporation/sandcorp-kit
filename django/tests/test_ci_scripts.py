"""CI 셸 스크립트(`tools/pgtpl.sh`·`mytpl.sh`·`ci-wait-apt.sh`) — 가짜 `docker` 로 망 없이 본다."""

import os
import stat
import subprocess
from pathlib import Path

import pytest

TOOLS = Path(__file__).resolve().parents[2] / "tools"

STUB = """#!/usr/bin/env bash
echo "$*" >> "$STUB_LOG"
case "$*" in
  *pg_restore*) cat >/dev/null ;;
  *pg_dump*|*mysqldump*) printf 'dump-bytes' ;;
  *"exec -i"*" mysql "*) cat >/dev/null ;;
  *"SELECT datname"*) echo kit_tpl_half ;;
esac
[ -z "${STUB_FAIL:-}" ] || case "$*" in *"$STUB_FAIL"*) exit 3 ;; esac
exit 0
"""


@pytest.fixture
def env(tmp_path: Path) -> dict[str, str]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    docker = bin_dir / "docker"
    docker.write_text(STUB, encoding="utf-8")
    docker.chmod(docker.stat().st_mode | stat.S_IXUSR)
    found = {
        **os.environ,
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "STUB_LOG": str(tmp_path / "docker.log"),
        "RUNNER_TEMP": str(tmp_path),
    }
    found.pop("STUB_FAIL", None)
    return found


def _run(env: dict[str, str], script: str, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", str(TOOLS / script), *args], env=env, capture_output=True, text=True, check=False
    )


def _calls(env: dict[str, str]) -> str:
    log = Path(env["STUB_LOG"])
    return log.read_text(encoding="utf-8") if log.exists() else ""


def test_pgtpl_restore_without_a_dump_only_writes_the_status(
    env: dict[str, str], tmp_path: Path
) -> None:
    status = tmp_path / "status"

    done = _run(env, "pgtpl.sh", "restore", "db", str(tmp_path / "dump"), str(status))

    assert done.returncode == 0 and status.exists()
    assert _calls(env) == ""


def test_pgtpl_save_then_restore(env: dict[str, str], tmp_path: Path) -> None:
    folder, status = tmp_path / "dump", tmp_path / "status"

    assert _run(env, "pgtpl.sh", "save", "db", str(folder), "kit_tpl_x").returncode == 0
    assert (folder / "template.dump").read_text() == "dump-bytes"
    assert _run(env, "pgtpl.sh", "restore", "db", str(folder), str(status)).returncode == 0

    assert status.exists()
    assert "pg_restore" in _calls(env) and "dropdb" not in _calls(env)


def test_pgtpl_failed_restore_drops_the_half_template(env: dict[str, str], tmp_path: Path) -> None:
    (tmp_path / "template.dump").write_text("broken")
    status = tmp_path / "status"

    done = _run(
        {**env, "STUB_FAIL": "pg_restore"}, "pgtpl.sh", "restore", "db", str(tmp_path), str(status)
    )

    assert done.returncode == 0 and status.exists()
    assert "dropdb -U postgres kit_tpl_half" in _calls(env)


def test_pgtpl_failed_save_leaves_no_dump(env: dict[str, str], tmp_path: Path) -> None:
    done = _run(
        {**env, "STUB_FAIL": "pg_dump"}, "pgtpl.sh", "save", "db", str(tmp_path), "kit_tpl_x"
    )

    assert done.returncode == 0
    assert list(tmp_path.glob("template.dump*")) == []


# `ci-static.sh` 가 돌리지 않는 검사기 → 저장소 전체를 훑는 시험.
REPOSITORY_SCANS = {
    "check_tenancy": "test_kit_and_demo_code_have_no_violations",
    "check_transitions": "test_repo_state_writes_match_moves_list",
    "check_adapters": "test_repository_is_clean",
    "check_clients": "test_the_repository_passes",
    "check_test_time": "test_repository_tests_do_not_depend_on_time",
}


@pytest.mark.parametrize(("checker", "scan"), sorted(REPOSITORY_SCANS.items()))
def test_checker_left_out_of_ci_static_is_run_by_a_repository_scan(checker: str, scan: str) -> None:
    static = (TOOLS / "ci-static.sh").read_text(encoding="utf-8")
    tests = (Path(__file__).parent / f"test_{checker}.py").read_text(encoding="utf-8")

    assert f"{checker}.py" not in static
    assert f"def {scan}(" in tests


@pytest.mark.parametrize(("status", "code"), [("0", 0), ("100", 1)])
def test_wait_apt_returns_the_install_result(
    env: dict[str, str], tmp_path: Path, status: str, code: int
) -> None:
    (tmp_path / "apt.status").write_text(status)
    (tmp_path / "apt.log").write_text("apt-log-line\n")

    done = _run(env, "ci-wait-apt.sh")

    assert done.returncode == code
    assert "apt-log-line" in done.stdout


def test_mytpl_restore_without_a_dump_only_writes_the_status(
    env: dict[str, str], tmp_path: Path
) -> None:
    status = tmp_path / "status"

    done = _run(env, "mytpl.sh", "restore", "db", str(tmp_path / "dump"), str(status), "test_x")

    assert done.returncode == 0 and status.exists()
    assert _calls(env) == ""


def test_mytpl_save_then_restore(env: dict[str, str], tmp_path: Path) -> None:
    folder, status = tmp_path / "dump", tmp_path / "status"

    assert _run(env, "mytpl.sh", "save", "db", str(folder), "test_x").returncode == 0
    assert (folder / "template.sql").read_text() == "dump-bytes"
    done = _run(env, "mytpl.sh", "restore", "db", str(folder), str(status), "test_x")

    assert done.returncode == 0 and status.exists()
    assert "CREATE DATABASE `test_x`" in _calls(env) and "DROP DATABASE" not in _calls(env)


def test_mytpl_failed_restore_drops_the_half_database(env: dict[str, str], tmp_path: Path) -> None:
    (tmp_path / "template.sql").write_text("broken")
    status = tmp_path / "status"
    failing = {**env, "STUB_FAIL": "exec -i"}

    done = _run(failing, "mytpl.sh", "restore", "db", str(tmp_path), str(status), "test_x")

    assert done.returncode == 0 and status.exists()
    assert "DROP DATABASE IF EXISTS `test_x`" in _calls(env)


def test_mytpl_failed_save_leaves_no_dump(env: dict[str, str], tmp_path: Path) -> None:
    failing = {**env, "STUB_FAIL": "mysqldump"}

    done = _run(failing, "mytpl.sh", "save", "db", str(tmp_path), "test_x")

    assert done.returncode == 0 and list(tmp_path.glob("template.sql*")) == []


@pytest.mark.parametrize(("script", "db"), [("pgtpl.sh", ()), ("mytpl.sh", ("test_x",))])
def test_restore_without_a_dump_builds_before_writing_the_status(
    env: dict[str, str], tmp_path: Path, script: str, db: tuple[str, ...]
) -> None:
    status, seen = tmp_path / "status", tmp_path / "seen"
    build = f'[ -f "{status}" ] && echo late > "{seen}" || echo first > "{seen}"'

    done = _run(
        {**env, "KIT_TEST_DB_BUILD": build},
        script,
        "restore",
        "db",
        str(tmp_path / "dump"),
        str(status),
        *db,
    )

    assert done.returncode == 0 and status.exists()
    assert seen.read_text() == "first\n"


@pytest.mark.parametrize(
    ("script", "dump", "fail", "db"),
    [
        ("pgtpl.sh", "template.dump", "pg_restore", ()),
        ("mytpl.sh", "template.sql", "exec -i", ("test_x",)),
    ],
)
def test_restore_builds_only_when_the_dump_does_not_load(
    env: dict[str, str], tmp_path: Path, script: str, dump: str, fail: str, db: tuple[str, ...]
) -> None:
    (tmp_path / dump).write_text("dump")
    built = tmp_path / "built"
    building = {**env, "KIT_TEST_DB_BUILD": f'touch "{built}"'}
    args = ("restore", "db", str(tmp_path), str(tmp_path / "status"), *db)

    assert _run(building, script, *args).returncode == 0
    assert not built.exists()
    assert _run({**building, "STUB_FAIL": fail}, script, *args).returncode == 0
    assert built.exists()


def test_restore_survives_a_failed_build(env: dict[str, str], tmp_path: Path) -> None:
    status = tmp_path / "status"
    failing = {**env, "KIT_TEST_DB_BUILD": "exit 3"}

    done = _run(failing, "pgtpl.sh", "restore", "db", str(tmp_path / "dump"), str(status))

    assert done.returncode == 0 and status.exists() and "pytest 가 만든다" in done.stdout


def test_bytecode_wait_returns_once_the_background_compile_is_done(
    env: dict[str, str], tmp_path: Path
) -> None:
    uv = tmp_path / "bin" / "uv"
    uv.write_text('#!/usr/bin/env bash\necho "$*" >> "$STUB_LOG"\n', encoding="utf-8")
    uv.chmod(uv.stat().st_mode | stat.S_IXUSR)

    assert _run(env, "ci-static.sh", "bytecode-start").returncode == 0
    done = _run(env, "ci-static.sh", "bytecode-wait")

    assert done.returncode == 0 and "::warning::" not in done.stdout
    assert (tmp_path / "bytecode.done").exists()
    assert "compileall" in _calls(env)
