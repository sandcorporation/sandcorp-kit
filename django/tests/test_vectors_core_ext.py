"""코어 확장 벡터(`spec/vectors/core/ext/`) — Registry 와 공통 해석 경계 ①–⑥(M0.1 X01).

Spring S01 이 같은 벡터로 돈다. 시험 자리 `demo.box` 와 어댑터 클래스는 여기서 만든다.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from contextlib import ExitStack, contextmanager
from typing import Any, ClassVar

import pytest
from django.core.exceptions import ImproperlyConfigured
from django.test import override_settings

from sandcorp_kit.core.checks import check_slots
from sandcorp_kit.core.ext import AccountRef, Adapter, Registry, Slot
from sandcorp_kit.core.ext import registry as registry_module
from sandcorp_kit.core.ext.testing import unsealed
from tests.vectors import Case, cases, load

REGISTRY = load("core/ext/registry.json")
SLOT = load("core/ext/slot.json")
FIXTURE = SLOT["fixtures"]

# --- Registry ---


def _validate(key: str, value: Mapping[str, str]) -> None:
    if not value["id"].startswith("ok"):
        raise ImproperlyConfigured(f"{key}: id 가 ok 로 시작하지 않는다")


def _entries(registry: Registry[str, Mapping[str, str]]) -> list[list[str]]:
    return [[k, v["id"], v["meta"]] for k, v in registry.all().items()]


def _run_steps(registry: Registry[str, Mapping[str, str]], steps: list[Case]) -> None:
    for step in steps:
        op = step["op"]
        if op == "register":
            registry.register(step["key"], step["value"], replace=step.get("replace", False))
        elif op == "get":
            assert registry.get(step["key"]) == step["expect"]
        elif op == "seal":
            registry_module._unsealed[0] = False
        elif op == "override":
            with registry.override(step["entries"], clear=step.get("clear", False)):
                if "entries_inside" in step:
                    assert _entries(registry) == step["entries_inside"]
        else:
            assert op == "nested_wrong_order"
            outer, inner = registry.override({}), registry.override({})
            outer.__enter__()
            inner.__enter__()
            outer.__exit__(None, None, None)


@pytest.mark.parametrize("case", cases(REGISTRY, {"steps", "testing"}))
def test_registry_vector(case: Case) -> None:
    with unsealed():
        registry: Registry[str, Mapping[str, str]] = Registry(
            "vector.registry", identity=lambda v: v["id"], validate=_validate
        )
        testing = case.get("testing", True)
        with override_settings(SANDCORP_KIT={"TESTING": testing}):
            expect = case["expect"]
            if "error" not in expect:
                _run_steps(registry, case["steps"])
                assert _entries(registry) == expect["entries"]
                return
            with pytest.raises(Exception) as raised:
                _run_steps(registry, case["steps"])
            # 벡터의 갈래 이름 — 구현의 하위 클래스(Django `RegistrySealed` 등)도 그 갈래다
            assert expect["error"] in {c.__name__ for c in type(raised.value).__mro__}
            if "also" in expect:
                assert expect["also"] in {c.__name__ for c in type(raised.value).__mro__}
            if "after" in expect:
                assert _entries(registry) == expect["after"]


# --- Slot: 공통 해석 경계 ---


class Box:
    """시험 자리 인터페이스 — `put(item, *, urgent)`."""

    def put(self, item: str, *, urgent: bool = False) -> str:
        raise NotImplementedError


class _Counted(Adapter):
    fake: ClassVar[bool] = False
    made: ClassVar[list[str]] = []

    def __init__(self, options: Mapping[str, object], *, account: AccountRef) -> None:
        super().__init__(options, account=account)
        _Counted.made.append(type(self).__name__)

    def put(self, item: str, *, urgent: bool = False) -> str:
        return item


def _put_other(self: object, thing: str, *, urgent: bool = False) -> str:
    return thing


def _adapter_class(name: str, spec: Case) -> type[Adapter]:
    attrs: dict[str, Any] = {  # Any: 벡터가 정하는 클래스 속성
        "name": name,
        "capabilities": frozenset(spec.get("capabilities", ())),
        "required_options": frozenset(spec.get("required_options", ())),
        "__module__": __name__,
    }
    if spec.get("fake") is not None:
        attrs["fake"] = spec["fake"]
    interface = spec.get("interface", "ok")
    if interface == "params":
        attrs["put"] = _put_other
    bases: tuple[type, ...] = (_Counted,)
    if interface == "missing":
        bases = (_NoPut,)
    if spec.get("fake") is None:
        bases = (_Undeclared,)
    return type(spec["class"], bases, attrs)


class _NoPut(Adapter):
    fake: ClassVar[bool] = False


class _Undeclared(Adapter):
    """fake 선언 없음(바탕 `Adapter` 의 주석만)."""

    def put(self, item: str, *, urgent: bool = False) -> str:
        return item


def _make_classes() -> dict[str, str]:
    paths: dict[str, str] = {}
    for name, spec in FIXTURE["adapters"].items():
        if spec.get("module") == "missing":
            paths[name] = f"tests.no_such_adapter_module.{spec['class']}"
            continue
        cls = _adapter_class(name, spec)
        globals()[cls.__name__] = cls
        paths[name] = f"{__name__}.{cls.__name__}"
    return paths


PATHS = _make_classes()


@contextmanager
def demo_box(case: Case) -> Iterator[Slot[Adapter]]:
    spec = FIXTURE["slot"]
    with unsealed():
        slot: Slot[Adapter] = Slot(
            spec["name"],
            Box,
            cardinality=spec["cardinality"],
            keys=spec["keys"],
            default=spec["default"],
            required=case.get("required", False),
            fake=spec["fake"],
            adapters=PATHS,
            capabilities=spec["capabilities"],
            requires=spec["requires"],
            fallback=spec["fallback"],
        )
    yield slot


def kit(case: Case) -> dict[str, object]:
    rule = case.get("policy", {})
    config: dict[str, object] = {
        "TESTING": rule.get("testing", False),
        "DEMO_MODE": rule.get("demo", False),
        "DEMO_LIVE": rule.get("demo_live", False),
        "ALLOW_FAKE": rule.get("allow_fake", False),
    }
    if "slots" in case:
        config["SLOTS"] = {"demo.box": case["slots"]}
    if "accounts" in case:
        config["ADAPTERS"] = {"demo.box": case["accounts"]}
    return config


def check_ids() -> list[str]:
    return sorted({str(m.id) for m in check_slots() if m.msg.startswith("demo.box")})


def _instance(cls_name: str) -> Adapter:
    cls = globals()[cls_name]
    return cls({}, account=AccountRef("demo.box", "x", "default", "default"))  # type: ignore[no-any-return]


@pytest.mark.parametrize(
    "case",
    cases(SLOT, {"op", "key", "policy", "slots", "accounts", "adapter", "required"}),
)
def test_slot_vector(case: Case) -> None:
    expect = case["expect"]
    rule = case.get("policy", {})
    with ExitStack() as stack:
        slot = stack.enter_context(demo_box(case))
        if case["op"] == "override":
            made = _instance(FIXTURE["adapters"][case["adapter"]]["class"])
        stack.enter_context(
            override_settings(SANDCORP_KIT=kit(case), DEBUG=rule.get("debug", False))
        )
        _Counted.made.clear()
        if case["op"] == "chain":
            assert slot.chain(case["key"]) == expect["chain"]
            return
        if case["op"] == "override":
            if "error" in expect:
                with pytest.raises(Exception) as raised:
                    stack.enter_context(slot.override({case["key"]: made}))
                assert type(raised.value).__name__ == expect["error"]
                return
            stack.enter_context(slot.override({case["key"]: made}))
            binding = slot.describe(case["key"])
            got = {"adapter": binding.adapter, "source": binding.source, "fake": binding.fake}
            assert got == expect
            assert slot.resolve(case["key"]) is made
            return
        assert check_ids() == expect["check"]
        if "error" in expect:
            with pytest.raises(Exception) as raised:
                slot.resolve(case["key"])
            assert type(raised.value).__name__ == expect["error"], raised.value
            if "also" in expect:
                assert expect["also"] in {c.__name__ for c in type(raised.value).__mro__}
            for text in expect.get("message_contains", []):
                assert text in str(raised.value)
            assert len(_Counted.made) == expect["instances"]
            return
        instance = slot.resolve(case["key"])
        binding = slot.describe(case["key"])
        assert isinstance(instance, Adapter)
        got = {
            "adapter": binding.adapter,
            "account": instance.account.id,
            "source": binding.source,
            "fake": binding.fake,
            "check": expect["check"],
        }
        assert got == expect
        assert type(instance).__name__ == FIXTURE["adapters"][binding.adapter]["class"]
