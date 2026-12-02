"""`tools/check_clients.py` — 서비스 클라이언트 행의 「유일한 입구」(#175)."""

import importlib.util
import subprocess
import sys
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).resolve().parents[2]
DJANGO = ROOT / "django"


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("check_clients", ROOT / "tools/check_clients.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclass 가 모듈을 찾는다
    spec.loader.exec_module(module)
    return module


check_clients = _load()


def _rules(tmp_path: Path, code: str, name: str = "app.py") -> list[str]:
    (tmp_path / name).write_text(code)
    return [v.rule for v in check_clients.check_paths([tmp_path])]


@pytest.mark.parametrize(
    "code",
    [
        "FederatedClient.objects.create(iss='i', client_id='c')",
        "FederatedClient.objects.get_or_create(iss='i', client_id='c')",
        "FederatedClient.objects.update_or_create(iss='i', client_id='c')",
        "FederatedClient.objects.filter(active=True).update(active=False)",
        "FederatedClient.objects.filter(active=True).delete()",
        "FederatedClient.objects.all().delete()",
        "ClientRoleAssignment.objects.create(client=c)",
        "ClientRoleAssignment.objects.bulk_create([])",
        "ClientRoleAssignment.objects.filter(client=c).delete()",
        "FederatedClient(iss='i', client_id='c').save()",
        "row = FederatedClient.objects.get(pk=1)\nrow.active = False\nrow.save()",
        "row = FederatedClient.objects.filter(pk=1).first()\nrow.delete()",
        "client, made = FederatedClient.objects.get_or_create(iss='i')\nclient.save()",
        "for row in ClientRoleAssignment.objects.all():\n    row.delete()",
        "m.FederatedClient.objects.create(iss='i')",
    ],
)
def test_writes_outside_the_service_are_flagged(tmp_path: Path, code: str) -> None:
    assert "K001" in _rules(tmp_path, code)


@pytest.mark.parametrize(
    "code",
    [
        "FederatedClient.objects.filter(iss='i').first()",
        "FederatedClient.objects.get(pk=1)",
        "ClientRoleAssignment.objects.filter(client=c).values_list('role__key')",
        "FederatedClient.objects.count()",
        "other.save()",
        "Booking.objects.create(name='x')\nBooking.objects.all().delete()",
        "row = Booking.objects.get(pk=1)\nrow.save()",
        "from sandcorp_kit.auth import clients\nclients.disable_client('i', 'c', principal=p)",
        "FederatedClient.objects.create(iss='i')  # check_clients: allow — 이관 도구",
    ],
)
def test_reads_other_models_and_allowed_lines_pass(tmp_path: Path, code: str) -> None:
    assert _rules(tmp_path, code) == []


def test_allowed_places_are_not_scanned(tmp_path: Path) -> None:
    write = "FederatedClient.objects.create(iss='i')"
    for sub, name in (
        ("auth", "clients.py"),
        ("auth/migrations", "0003_federated.py"),
        ("tests", "helpers.py"),
        ("tests", "test_x.py"),
    ):
        (tmp_path / sub).mkdir(parents=True, exist_ok=True)
        (tmp_path / sub / name).write_text(write)
    assert check_clients.check_paths([tmp_path]) == []
    (tmp_path / "auth" / "other.py").write_text(write)
    assert [v.rule for v in check_clients.check_paths([tmp_path])] == ["K001"]


def test_the_repository_passes() -> None:
    done = subprocess.run(
        [sys.executable, str(ROOT / "tools/check_clients.py"), "src", "example"],
        cwd=DJANGO,
        capture_output=True,
        text=True,
        check=False,
    )
    assert (done.returncode, done.stdout) == (0, "")
