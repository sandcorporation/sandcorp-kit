"""`ops/backup.sh`·`ops/restore-check.sh` — 가짜 `docker` 로 순서·결과 기록만 본다."""

import json
import os
import stat
import subprocess
import tarfile
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

OPS = Path(__file__).resolve().parents[3] / "ops"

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


def _storage_tar(path: Path) -> Path:
    """`backup.sh` 가 만드는 모양 — `storage/` 아래에 파일이 든 tar."""
    source = path.parent / "pack" / "storage" / "t1"
    source.mkdir(parents=True, exist_ok=True)
    (source / "file.bin").write_bytes(b"restored-bytes")
    with tarfile.open(path, "w") as archive:
        archive.add(path.parent / "pack" / "storage", arcname="storage")
    return path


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
    _storage_tar(storage)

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
    _storage_tar(storage)

    assert _run("restore-check.sh", stub, "step", "keys").returncode == 0
    result = _run("restore-check.sh", stub, "step", "restore", str(dump), str(storage))

    assert result.returncode == 0, result.stderr
    assert (tmp_path / "state" / "purge-replay.marker").exists()


def test_restore_requires_a_ledger_for_reapply(stub: dict[str, str]) -> None:
    result = _run("restore-check.sh", stub, "step", "reapply")

    assert result.returncode == 64
    assert "--ledger" in result.stderr


def test_restore_unpacks_the_storage_bundle_and_runs_against_it(
    stub: dict[str, str], tmp_path: Path
) -> None:
    ledger = tmp_path / "ledger"
    ledger.mkdir()
    dump, storage = tmp_path / "db.dump", tmp_path / "storage.tar"
    dump.write_bytes(b"x")
    _storage_tar(storage)

    result = _run("restore-check.sh", stub, "run", str(dump), str(storage), "--ledger", str(ledger))

    assert result.returncode == 0, result.stderr
    restored = tmp_path / "state" / "restored" / "storage"
    assert (restored / "t1" / "file.bin").read_bytes() == b"restored-bytes"
    log = Path(stub["STUB_LOG"]).read_text(encoding="utf-8").splitlines()
    manage_calls = [line for line in log if "manage.py" in line and "kit_privacy keys" not in line]
    assert len(manage_calls) == 3  # reapply·rotate·kit_check — 모두 복원본 위에서
    assert all(f"{restored}:/data/storage" in line for line in manage_calls)


@pytest.mark.parametrize("bundle", ["garbage", "no-storage-dir"])
def test_restore_rejects_a_storage_bundle_that_is_not_a_backup(
    stub: dict[str, str], tmp_path: Path, bundle: str
) -> None:
    ledger = tmp_path / "ledger"
    ledger.mkdir()
    dump, storage = tmp_path / "db.dump", tmp_path / "storage.tar"
    dump.write_bytes(b"x")
    if bundle == "garbage":
        storage.write_bytes(b"x")
    else:
        (tmp_path / "other").mkdir()
        (tmp_path / "other" / "f").write_text("x", encoding="utf-8")
        with tarfile.open(storage, "w") as archive:
            archive.add(tmp_path / "other", arcname="other")

    result = _run("restore-check.sh", stub, "run", str(dump), str(storage), "--ledger", str(ledger))

    assert result.returncode != 0
    assert "복원 점검 통과" not in result.stdout
    assert not (tmp_path / "state" / "restore.ok").exists()


def _old_backup(folder: Path, at: datetime) -> str:
    stamp = at.strftime("%Y%m%dT%H%M%SZ")
    for name in (f"db-{stamp}.dump", f"storage-{stamp}.tar", f"SHA256SUMS-{stamp}"):
        (folder / name).write_bytes(b"old")
    return stamp


def _expected_kept(stamps: list[str]) -> set[str]:
    """일 7·주 4·월 6 — 그날·그 주·그 달의 가장 늦은 백업만, 최근 것부터 센다."""
    kept: set[str] = set()
    for key, limit in (
        (lambda d: d.date(), 7),
        (lambda d: d.isocalendar()[:2], 4),
        (lambda d: (d.year, d.month), 6),
    ):
        seen: list[object] = []
        for stamp in sorted(stamps, reverse=True):
            moment = datetime.strptime(stamp, "%Y%m%dT%H%M%SZ")
            k = key(moment)
            if k not in seen:
                seen.append(k)
                if len(seen) <= limit:
                    kept.add(stamp)
    return kept


def test_backup_keeps_seven_daily_four_weekly_six_monthly(
    stub: dict[str, str], tmp_path: Path
) -> None:
    folder = tmp_path / "backups"
    folder.mkdir()
    # clock-allow — 바깥 셸 스크립트가 실제 시각으로 보존 기간을 판정한다
    today = datetime.now(UTC).replace(hour=3, minute=0, second=0, microsecond=0)
    # 최근 열흘은 하루에 두 번(03시·15시), 그 뒤 8개월은 닷새마다 한 번.
    moments = [today - timedelta(days=d, hours=-12 * h) for d in range(1, 11) for h in (0, 1)]
    moments += [today - timedelta(days=d) for d in range(15, 250, 5)]
    stamps = [_old_backup(folder, moment) for moment in moments]

    result = _run("backup.sh", stub)

    assert result.returncode == 0, result.stderr
    new = {p.name.removeprefix("db-").removesuffix(".dump") for p in folder.glob("db-*.dump")}
    fresh = new - set(stamps)
    assert len(fresh) == 1
    expected = _expected_kept([*stamps, *fresh])
    assert new == expected
    assert 7 <= len(new) <= 7 + 4 + 6
    # 묶음의 세 파일은 함께 남거나 함께 사라진다.
    for stamp in expected:
        assert (folder / f"storage-{stamp}.tar").exists()
        assert (folder / f"SHA256SUMS-{stamp}").exists()
    assert len(list(folder.glob("storage-*.tar"))) == len(new)
    assert len(list(folder.glob("SHA256SUMS-*"))) == len(new)


def test_backup_failure_does_not_prune_older_backups(stub: dict[str, str], tmp_path: Path) -> None:
    folder = tmp_path / "backups"
    folder.mkdir()
    # clock-allow — 바깥 셸 스크립트가 실제 시각으로 보존 기간을 판정한다
    old = datetime.now(UTC) - timedelta(days=300)
    stamp = _old_backup(folder, old)

    result = _run("backup.sh", {**stub, "STUB_FAIL": "pg_dump"})

    assert result.returncode == 1
    assert (folder / f"db-{stamp}.dump").exists()
