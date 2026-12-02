"""`ops/backup.sh`·`ops/restore-check.sh` — 가짜 `docker` 로 순서·결과 기록만 본다."""

import json
import os
import stat
import subprocess
from pathlib import Path

import pytest

OPS = Path(__file__).resolve().parents[2] / "ops"

pytestmark = pytest.mark.skipif(not OPS.is_dir(), reason="ops/ 가 없는 묶음")

STUB = """#!/usr/bin/env bash
echo "$*" >> "$STUB_LOG"
case "$*" in
  *pg_dump*) printf 'dump-bytes' ;;
  *"tar -C /data"*) printf 'tar-bytes' ;;
  *pg_restore*) cat >/dev/null ;;
esac
[ -z "${STUB_FAIL:-}" ] || case "$*" in *"$STUB_FAIL"*) exit 3 ;; esac
exit 0
"""


@pytest.fixture
def stub(tmp_path: Path) -> dict[str, str]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    docker = bin_dir / "docker"
    docker.write_text(STUB, encoding="utf-8")
    docker.chmod(docker.stat().st_mode | stat.S_IXUSR)
    env = {
        **os.environ,
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "STUB_LOG": str(tmp_path / "docker.log"),
        "KIT_BACKUP_DIR": str(tmp_path / "backups"),
        "RESTORE_STATE": str(tmp_path / "state"),
        "KIT_ENCRYPTION_KEYS": "k1:placeholder",
        "KIT_BLIND_INDEX_KEY": "placeholder",
    }
    env.pop("STUB_FAIL", None)
    return env


def _run(script: str, env: dict[str, str], *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", str(OPS / script), *args], env=env, capture_output=True, text=True, check=False
    )


def _status(env: dict[str, str]) -> dict[str, object]:
    path = Path(env["KIT_BACKUP_DIR"]) / "status.json"
    data: dict[str, object] = json.loads(path.read_text(encoding="utf-8"))
    return data


def test_backup_writes_files_and_ok_status(stub: dict[str, str]) -> None:
    result = _run("backup.sh", stub)

    assert result.returncode == 0, result.stderr
    status = _status(stub)
    assert status["ok"] is True
    assert status["step"] == "done"
    files = status["files"]
    assert isinstance(files, list) and len(files) == 2
    folder = Path(stub["KIT_BACKUP_DIR"])
    assert {p.name for p in folder.iterdir() if p.suffix in {".dump", ".tar"}} == set(files)
    assert not list(folder.glob("*.part"))
    assert list(folder.glob("SHA256SUMS-*"))


def test_backup_failure_records_the_step_and_exits_1(stub: dict[str, str]) -> None:
    result = _run("backup.sh", {**stub, "STUB_FAIL": "pg_dump"})

    assert result.returncode == 1
    assert _status(stub)["ok"] is False
    assert _status(stub)["step"] == "dump"
    assert not list(Path(stub["KIT_BACKUP_DIR"]).glob("db-*"))


def test_backup_does_not_carry_the_ledger_or_keys(stub: dict[str, str]) -> None:
    _run("backup.sh", stub)

    log = Path(stub["STUB_LOG"]).read_text(encoding="utf-8")
    assert "ledger" not in log
    assert "KEYS" not in log


@pytest.mark.parametrize("step", ["restore", "reapply", "reencrypt", "boot"])
def test_restore_refuses_a_step_out_of_order(
    stub: dict[str, str], tmp_path: Path, step: str
) -> None:
    ledger = tmp_path / "ledger"
    ledger.mkdir()
    dump, storage = tmp_path / "db.dump", tmp_path / "storage.tar"
    dump.write_bytes(b"x")
    storage.write_bytes(b"x")
    args = [dump, storage, "--ledger", ledger] if step == "restore" else ["--ledger", ledger]

    result = _run("restore-check.sh", stub, "step", step, *(str(a) for a in args))

    assert result.returncode == 2
    assert "먼저 끝내야" in result.stderr
    assert not (tmp_path / "docker.log").exists() or "pg_restore" not in Path(
        stub["STUB_LOG"]
    ).read_text(encoding="utf-8")


def test_restore_run_goes_through_every_step_in_order(stub: dict[str, str], tmp_path: Path) -> None:
    ledger = tmp_path / "ledger"
    ledger.mkdir()
    dump, storage = tmp_path / "db.dump", tmp_path / "storage.tar"
    dump.write_bytes(b"x")
    storage.write_bytes(b"x")

    result = _run("restore-check.sh", stub, "run", str(dump), str(storage), "--ledger", str(ledger))

    assert result.returncode == 0, result.stderr
    assert [line for line in result.stdout.splitlines() if line.startswith("== ")] == [
        "== keys",
        "== restore",
        "== reapply",
        "== reencrypt",
        "== boot",
    ]
    log = Path(stub["STUB_LOG"]).read_text(encoding="utf-8")
    order = [log.index(word) for word in ("kit_privacy keys", "pg_restore", "reapply-purges")]
    assert order == sorted(order)
    assert log.index("reapply-purges") < log.index("kit_privacy rotate") < log.index("kit_check")


def test_restore_needs_keys_before_anything(stub: dict[str, str], tmp_path: Path) -> None:
    result = _run("restore-check.sh", {**stub, "STUB_FAIL": "kit_privacy keys"}, "step", "keys")

    assert result.returncode != 0
    assert "복원 전에" in result.stderr
    assert not (tmp_path / "state" / "keys.ok").exists()


def test_restore_marks_replay_pending_until_reapply(stub: dict[str, str], tmp_path: Path) -> None:
    ledger = tmp_path / "ledger"
    ledger.mkdir()
    dump, storage = tmp_path / "db.dump", tmp_path / "storage.tar"
    dump.write_bytes(b"x")
    storage.write_bytes(b"x")

    assert _run("restore-check.sh", stub, "step", "keys").returncode == 0
    result = _run("restore-check.sh", stub, "step", "restore", str(dump), str(storage))

    assert result.returncode == 0, result.stderr
    assert (tmp_path / "state" / "purge-replay.marker").exists()


def test_restore_requires_a_ledger_for_reapply(stub: dict[str, str]) -> None:
    result = _run("restore-check.sh", stub, "step", "reapply")

    assert result.returncode == 64
    assert "--ledger" in result.stderr
