"""`tools/check_adapters.py` — 공통 해석 경계 밖 어댑터 생성 금지(M0.1 불변식 ②)."""

import ast
import importlib.util
import sys
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).resolve().parents[3]
DJANGO = ROOT / "django"


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "check_adapters", ROOT / "tools/check_adapters.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclass 가 모듈을 찾는다
    spec.loader.exec_module(module)
    return module


check_adapters = _load()

ADAPTER_MODULE = """
from sandcorp_kit.core.ext import Adapter

class SolapiChannel(Adapter):
    fake = False

class Child(SolapiChannel):
    fake = False
"""

SLOTS = """
from sandcorp_kit.core.ext import Slot
channel = Slot("shop.erp", object, fake="fake",
               adapters={"erp": "shop.erp.ErpClient", "fake": "shop.fake.FakeErp"})
channel.adapter("cloud", "shop.cloud.CloudErp")
"""


def _rules(tmp_path: Path, code: str, *, name: str = "code.py") -> list[str]:
    pkg = tmp_path / "src" / "shop"
    pkg.mkdir(parents=True, exist_ok=True)
    (pkg / "solapi.py").write_text(ADAPTER_MODULE)
    (pkg / "slots.py").write_text(SLOTS)
    (pkg / name).write_text(code)
    return [v.rule for v in check_adapters.check_paths([tmp_path])]


@pytest.mark.parametrize(
    ("code", "rule"),
    [
        ("from shop.solapi import SolapiChannel\nSolapiChannel({}, account=a)", "A001"),
        ("from shop import solapi\nsolapi.SolapiChannel({}, account=a)", "A001"),
        ("from shop.solapi import Child\nChild({}, account=a)", "A001"),  # 간접 상속
        ("ErpClient({})", "A001"),  # slots.py 이름표의 고객 클래스
        ("CloudErp({})", "A001"),  # slot.adapter(...) 이름표
        ("from shop.solapi import SolapiChannel\nX = SolapiChannel", "A002"),
        ("from shop import solapi\nX: type = solapi.SolapiChannel", "A002"),
        ("from shop.solapi import SolapiChannel as X", "A002"),
        ("import functools\nfunctools.partial(SolapiChannel, {})", "A003"),
        ("from functools import partial\npartial(SolapiChannel)", "A003"),
        ("getattr(mod, 'SolapiChannel')", "A003"),
        ("import_string('shop.erp.ErpClient')", "A003"),
        ("import importlib\nimportlib.import_module('shop.solapi')", "A003"),
        ("from importlib import import_module\nimport_module('shop.erp')", "A003"),
        ("getattr(mod, 'Solapi' + 'Channel')", "A003"),  # 상수 조립
        ("getattr(mod, f'Solapi{\"Channel\"}')", "A003"),
        ("vars(mod)['SolapiChannel']", "A003"),  # 이름공간 사전
        ("mod.__dict__['SolapiChannel']", "A003"),
        ("from shop.solapi import SolapiChannel\nMAKERS = {'sms': SolapiChannel}", "A002"),
        ("from shop.solapi import SolapiChannel\nMAKERS = [SolapiChannel]", "A002"),
        ("type(channel)({}, account=a)", "A005"),  # 인스턴스의 클래스로 새로
        ("channel.__class__({}, account=a)", "A005"),
    ],
)
def test_rejects(tmp_path: Path, code: str, rule: str) -> None:
    assert rule in _rules(tmp_path, code)


def test_slots_file_must_not_import_adapter_module(tmp_path: Path) -> None:
    code = SLOTS + "from shop import solapi\nimport shop.erp\n"
    assert _rules(tmp_path, code, name="slots.py") == ["A004", "A004"]


@pytest.mark.parametrize(
    "code",
    [
        "from shop.solapi import SolapiChannel\nsolapi = SolapiChannel.name",  # 속성 읽기
        "from shop.solapi import SolapiChannel\nissubclass(x, SolapiChannel)",
        "from shop.solapi import SolapiChannel",  # 별칭 없는 import(형식 주석 등)
        "import importlib\nimportlib.import_module(name)",  # 동적 — 실행 중 경계가 잡는다
        "getattr(mod, 'other')",
        "getattr(mod, 'Sol' + suffix)",  # 상수가 아닌 조립 — 실행 중 경계가 잡는다
        "MAKERS = {'sms': 1}",
        "from shop.solapi import SolapiChannel, Child\nisinstance(x, (SolapiChannel, Child))",
        "kind = type(channel)",  # 클래스 읽기(호출 아님)
        "slot.resolve('sms')",
        "SolapiChannel({})  # check_adapters: allow — 문서 예시",
    ],
)
def test_allows(tmp_path: Path, code: str) -> None:
    assert _rules(tmp_path, code) == []


@pytest.mark.parametrize(
    "where", [("tests",), ("core", "ext", "boundary.py"), ("core", "ext", "testing.py")]
)
def test_exempt_places(tmp_path: Path, where: tuple[str, ...]) -> None:
    _rules(tmp_path, "")
    target = tmp_path.joinpath("src", "sandcorp_kit", *where)
    if target.suffix != ".py":
        target = target / "test_x.py"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("from shop.solapi import SolapiChannel\nSolapiChannel({}, account=a)\n")
    assert [v.rule for v in check_adapters.check_paths([tmp_path])] == []


def test_test_doubles_do_not_count_as_adapters(tmp_path: Path) -> None:
    """시험 폴더의 흉내 어댑터 이름은 키트 코드에서 같은 이름 호출을 막지 않는다."""
    tests = tmp_path / "tests"
    tests.mkdir()
    (tests / "doubles.py").write_text(
        "from sandcorp_kit.core.ext import Adapter\nclass Recorder(Adapter):\n    fake = True\n"
    )
    assert _rules(tmp_path, "Recorder()") == []


def test_repository_is_clean(kit_and_demo_parsed: dict[Path, tuple[str, ast.Module]]) -> None:
    assert check_adapters.check_parsed(kit_and_demo_parsed) == []
