"""`manage.py kit_slots list` — 자리·유효 바인딩·출처·fake·능력·Registry 개수(M0.1 「관리」).

어댑터를 만들지 않고 비밀을 내지 않는다. 키마다 공통 해석 경계 ①–⑤(`boundary.check_binding`)를
돌아 문제를 그 줄에 적고, 하나라도 있으면 표를 다 낸 뒤 첫 문제로 종료 1(`KitCommand` 경계).
`bind <tenant> <slot> [<key>] <adapter> --account <별칭>`·`unbind <tenant> <slot> [<key>]` 는
`bindings.bind`·`unbind`(감사 `core.slot_binding.changed`), `accounts` 는 계정 `ID`별 미확정 기록
개수(옛 계정을 지워도 되는지), `unassigned` 는 계정이 빈 옛 기록, `assign <tenant> <slot> [<key>]
<adapter> --account <별칭>` 은 그 기록에 계정을 정한다(bind 와 같은 경계).
"""

from argparse import ArgumentParser
from typing import Any, cast

from sandcorp_kit.core.commands import KitCommand
from sandcorp_kit.core.ext import Slot, SlotMisconfigured, all_slots, bindings, registries
from sandcorp_kit.core.ext.boundary import alias_for_id, capabilities, check_binding, slot_keys
from sandcorp_kit.core.ext.errors import InvalidBinding
from sandcorp_kit.core.ext.slot import slot_named
from sandcorp_kit.core.models import Tenant

ACTIONS = ("list", "bind", "unbind", "accounts", "unassigned", "assign")


def _tenant(slug: str) -> Tenant:
    found = Tenant.objects.filter(slug=slug).first()
    if found is None:
        raise InvalidBinding(f"모르는 테넌트 {slug!r}", fields={"tenant": ["not_found"]})
    return found


def _slug(tenant_id: str) -> str:
    found = Tenant.objects.filter(pk=tenant_id).values_list("slug", flat=True).first()
    return found or tenant_id


def _target(target: list[str], *, with_adapter: bool) -> tuple[Tenant, str, str, str]:
    """<tenant> <slot> [<key>] [<adapter>] — 키는 keyed 자리에만."""
    need = 3 if with_adapter else 2
    if len(target) not in (need, need + 1):
        usage = "<tenant> <slot> [<key>]" + (" <adapter>" if with_adapter else "")
        raise InvalidBinding(f"인자: {usage}", fields={"target": ["invalid"]})
    tenant, slot, *rest = target
    adapter = rest.pop() if with_adapter else ""
    key = rest[0] if rest else ""
    return _tenant(tenant), slot, key, adapter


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
    help = "코어 확장: list·bind·unbind·accounts·unassigned·assign"

    def add_arguments(self, parser: ArgumentParser) -> None:
        parser.add_argument("action", choices=list(ACTIONS))
        parser.add_argument("target", nargs="*", help="<tenant> <slot> [<key>] [<adapter>]")
        parser.add_argument("--account", default="", help="계정 별칭(bind·assign)")

    def handle(self, *args: object, **options: object) -> None:
        action = str(options["action"])
        target = [str(t) for t in cast(list[object], options.get("target") or [])]
        if action == "list":
            self._list()
        elif action in ("bind", "assign"):
            tenant, slot, key, adapter = _target(target, with_adapter=True)
            account = str(options.get("account") or "")
            if not account:
                raise InvalidBinding(
                    "--account <별칭> 이 필요하다", fields={"account": ["required"]}
                )
            if action == "bind":
                bindings.bind(tenant, slot, key, adapter, account, via="kit_slots")
                self.stdout.write(f"bind {tenant.slug} {slot} {key or '-'} → {adapter}/{account}")
            else:
                n = bindings.assign(tenant, slot, key, adapter, account, via="kit_slots")
                self.stdout.write(
                    f"assign {tenant.slug} {slot} {key or '-'} → {adapter}/{account}: {n}건"
                )
        elif action == "unbind":
            tenant, slot, key, _ = _target(target, with_adapter=False)
            done = bindings.unbind(tenant, slot, key, via="kit_slots")
            self.stdout.write(
                f"unbind {tenant.slug} {slot} {key or '-'}: {'지움' if done else '없음'}"
            )
        elif action == "accounts":
            self._accounts()
        else:
            self.stdout.write("source\ttenant\tslot\tkey\tid")
            for u in bindings.unassigned():
                self.stdout.write(
                    "\t".join([u.source, _slug(u.tenant_id), u.slot, u.key or "-", u.pk])
                )

    def _accounts(self) -> None:
        self.stdout.write("slot\tadapter\taccount_id\talias\ttenant\tsource\tpending")
        for p in bindings.pending():
            if not p.adapter:
                continue  # 미배정 — unassigned 가 낸다
            slot = slot_named(p.slot)
            try:
                alias = "-" if slot is None else alias_for_id(slot, p.adapter, p.account_id)
            except SlotMisconfigured:
                alias = "(설정에 없음)"
            row = [
                p.slot,
                p.adapter,
                p.account_id,
                alias,
                _slug(p.tenant_id),
                p.source,
                str(p.count),
            ]
            self.stdout.write("\t".join(row))

    def _list(self) -> None:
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
