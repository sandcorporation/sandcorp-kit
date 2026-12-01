"""`manage.py kit_slots list` — 자리·유효 바인딩·출처·fake·능력·Registry 개수(M0.1 「관리」).

어댑터를 만들지 않고 비밀을 내지 않는다. 키마다 공통 해석 경계 ①–⑤(`boundary.check_binding`)를
돌아 문제를 그 줄에 적고, 하나라도 있으면 표를 다 낸 뒤 첫 문제로 종료 1(`KitCommand` 경계).
`bind`·`unbind`·`accounts`·`assign` 은 테넌트 바인딩(X04)이 더한다.
"""

from argparse import ArgumentParser
from typing import Any

from sandcorp_kit.core.commands import KitCommand
from sandcorp_kit.core.ext import Slot, SlotMisconfigured, all_slots, registries
from sandcorp_kit.core.ext.boundary import capabilities, check_binding, slot_keys

HEADER = ("slot", "key", "adapter", "account", "source", "fake", "capabilities", "problem")


def _row(slot: Slot[Any], key: str) -> tuple[list[str], SlotMisconfigured | None]:
    cells = [slot.name, key or "-", "-", "-", "-", "-", "-"]
    try:
        binding = slot.describe(key)
        cells[2:6] = [binding.adapter, binding.account, binding.source, str(binding.fake).lower()]
        cells[6] = ",".join(sorted(capabilities(slot, key))) or "-"
        check_binding(slot, key)
    except SlotMisconfigured as error:
        return [*cells, str(error)], error
    return [*cells, ""], None


class Command(KitCommand):
    help = "코어 확장: list(자리·바인딩·출처·fake·능력·Registry 개수)"

    def add_arguments(self, parser: ArgumentParser) -> None:
        parser.add_argument("action", choices=["list"])

    def handle(self, *args: object, **options: object) -> None:
        errors: list[SlotMisconfigured] = []
        self.stdout.write("\t".join(HEADER))
        for name, slot in sorted(all_slots().items()):
            try:
                keys = slot_keys(slot)
            except SlotMisconfigured as error:
                errors.append(error)
                self.stdout.write("\t".join([name, *["-"] * 6, str(error)]))
                continue
            for key in keys:
                cells, problem = _row(slot, key)
                if problem is not None:
                    errors.append(problem)
                self.stdout.write("\t".join(cells))
        self.stdout.write("")
        self.stdout.write("registry\tentries")
        for name, registry in sorted(registries().items()):
            self.stdout.write(f"{name}\t{len(registry.all())}")
        if errors:
            raise errors[0]
