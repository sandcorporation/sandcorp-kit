"""상태 전이표(spec/modules/core.md 「상태 전이표」, M0.2 ②).

흩어진 상태 쓰기를 한 자리로 모으는 얇은 층이다. 간선 이름·허용 출발 상태·도착 상태 하나를
선언하고, 상태 쓰기를 「지금 그 코드가 쓰는 조건 그대로」의 조건부 UPDATE 로 바꾼다.

- 임대(열 이름·주인 표지·길이·만료 회수 식)는 부르는 헬퍼가 소유한다 — 전이표는 `guard` 로
  받은 조건을 그대로 붙일 뿐 주인 조건을 만들거나 바꾸지 않는다.
- 결과는 바뀐 행 수뿐이다(`RETURNING` 을 쓰지 않는다). 직전 상태가 필요하면 헬퍼가 잠금
  조회로 읽는다.
- 이벤트·신호·감사는 전이를 부른 서비스 함수가 낸다(전이표는 순수하다).
- SQLite 는 개발·단위 시험 전용 — 경합 결과를 약속하지 않는다.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Final, Literal

from django.db import models
from django.db.models import Q

from sandcorp_kit.core.clock import now
from sandcorp_kit.core.errors import Conflict, KitConfigError, NotFound
from sandcorp_kit.core.ext.registry import Registry
from sandcorp_kit.core.scoped import update_rows

Kind = Literal["open", "leased", "done", "failed", "needs_human"]
OPEN: Final[Kind] = "open"  # 기다림
LEASED: Final[Kind] = "leased"  # 임대 중 처리
DONE: Final[Kind] = "done"  # 정상 끝 — 성공·취소·건너뜀
FAILED: Final[Kind] = "failed"  # 실패 끝 — 오류·만료
NEEDS_HUMAN: Final[Kind] = "needs_human"  # 사람 확인 대기
KINDS: Final = frozenset({OPEN, LEASED, DONE, FAILED, NEEDS_HUMAN})
TERMINAL: Final = frozenset({DONE, FAILED, NEEDS_HUMAN})


class _Any:
    """출발 상태 조건을 생략한다(지금 코드가 상태 조건 없이 저장하는 자리 그대로)."""

    def __repr__(self) -> str:
        return "ANY"


class _Now:
    """`where` 안 시각 자리표시 — 전이 때 지금 시계 값으로 바뀐다."""

    def __repr__(self) -> str:
        return "NOW"


ANY: Final = _Any()
NOW: Final = _Now()


class IllegalTransition(Conflict):
    """전이표에 없는 전이(지금 상태에서 그 간선을 쓸 수 없다). `extra` 에 `current`·`edge`."""

    code = "illegal_transition"


@dataclass(frozen=True, slots=True)
class Edge:
    """이름 있는 간선. 도착 상태는 하나다 — 여러 도착 상태로 끝나는 쓰기는 상태마다 간선을 둔다.

    `where` 는 상태 밖 적격 조건(지금 코드의 식 그대로, 시각은 `NOW`), `manual` 은 관리 명령만
    쓰는 간선(끝 상태에서 나갈 수 있는 유일한 간선)."""

    from_: frozenset[str] | _Any
    to: str
    where: Q | None = None
    manual: bool = False

    def __init__(
        self,
        from_: Iterable[str] | _Any,
        to: str,
        *,
        where: Q | None = None,
        manual: bool = False,
    ) -> None:
        object.__setattr__(self, "from_", from_ if isinstance(from_, _Any) else frozenset(from_))
        object.__setattr__(self, "to", to)
        object.__setattr__(self, "where", where)
        object.__setattr__(self, "manual", manual)


def _validate_machine(key: tuple[str, str], machine: StateMachine) -> None:
    """열거형 대조·끝 상태 간선·`initial` — 틀리면 선언·`replace`·`override` 가 거부된다."""
    if key != (machine.model._meta.label, machine.field):
        raise KitConfigError(f"전이표 키 {key} 가 {machine!r} 와 다르다")
    problems = machine.problems()
    if problems:
        raise KitConfigError(f"전이표 {key[0]}.{key[1]}: " + "; ".join(problems))


def _table(machine: StateMachine) -> tuple[object, ...]:
    """전이표의 동일성 — (모델 라벨, 필드)와 표 내용. 같은 표의 재선언(모듈 재적재)은 갱신,
    같은 (모델, 열)에 다른 표는 겹침(`RegistryConflict`, 설정 오류)."""
    return (
        machine.model._meta.label,
        machine.field,
        machine.error,
        tuple(sorted(machine.kinds.items())),
        machine.initial,
        tuple(sorted(machine.edges.items())),
        machine.imported,
    )


# 등록 표 — (모델 라벨, 필드) → 전이표.
MACHINES: Registry[tuple[str, str], StateMachine] = Registry(
    "core.transitions.machines", identity=_table, validate=_validate_machine
)

# 아직 전이표로 옮기지 않은 대상(모델 라벨 → 상태 열). 옮길 때 그 줄을 지운다. 상태 쓰기 검사기
# (`tools/check_transitions.py`)와 관리 화면 점검(`kit_core.E121`)이 MACHINES 와 함께 대상으로 본다.
UNMOVED: Final[dict[str, str]] = {}


class StateMachine:
    def __init__(
        self,
        model: type[models.Model],
        *,
        field: str = "status",
        error: type[Conflict] = IllegalTransition,
        kinds: Mapping[str, Kind],
        initial: Iterable[str],
        edges: Mapping[str, Edge],
        imported: Iterable[str] = (),
    ) -> None:
        self.model: type[models.Model] = model
        self.field: str = field
        self.error = error
        self.kinds = dict(kinds)
        self.initial = frozenset(initial)
        # 다른 시스템에서 옮겨 온 새 행이 더 가질 수 있는 상태 — 이력이 이미 정해진 행.
        self.imported = frozenset(imported)
        self.edges = dict(edges)
        MACHINES.register((model._meta.label, field), self)

    def __repr__(self) -> str:
        return f"StateMachine({self.model._meta.label}.{self.field})"

    # --- 순수 판단(DB 없음) ---

    def edge(self, name: str) -> Edge:
        try:
            return self.edges[name]
        except KeyError:
            raise KitConfigError(f"{self!r}: 없는 간선 {name!r}") from None

    def can(self, current: str, edge: str) -> bool:
        found = self.edge(edge)
        return isinstance(found.from_, _Any) or current in found.from_

    def check(self, current: str, edge: str) -> None:
        if not self.can(current, edge):
            raise self._illegal(current, edge)

    def check_initial(
        self, state: str, obj: models.Model | None = None, *, imported: bool = False
    ) -> None:
        """새 행이 이 상태로 만들어져도 되는가(`initial`). `obj` 를 주면 저장 전 행의 상태 칸을
        그 상태로 채운다(부른 쪽이 받은 새 인스턴스를 그대로 `save(force_insert=True)` 할 때).
        `imported=True` 는 앱 이전 가져오기 — 선언한 `imported` 상태도 허용한다."""
        allowed = self.initial | self.imported if imported else self.initial
        if state not in allowed:
            raise self.error(
                f"{self.model.__name__}: {state} 로 만들 수 없다",
                extra={"current": state, "edge": "create"},
            )
        if obj is not None:
            setattr(obj, self.field, state)

    def _no_state_field(self, fields: Mapping[str, object]) -> None:
        """`**fields` 에 상태 칸(이름·attname)이 오면 도착 상태를 덮는다 — 설정 오류."""
        column = self.model._meta.get_field(self.field)
        names = {self.field, getattr(column, "attname", self.field)}
        if names & fields.keys():
            raise KitConfigError(
                f"{self.model.__name__}: fields 에 상태 칸 {self.field} 을 줄 수 없다"
                " — 도착 상태는 간선이 정한다"
            )

    def _illegal(self, current: str, edge: str) -> Conflict:
        return self.error(
            f"{self.model.__name__}: {current} 에서 {edge} 할 수 없다",
            extra={"current": current, "edge": edge},
        )

    # --- 쓰기 ---

    def transition(
        self,
        qs: models.QuerySet[Any] | models.Manager[Any],
        pk: object,
        edge: str,
        *,
        guard: Q | None = None,
        **fields: object,
    ) -> int:
        """조건부 UPDATE — `<field>=to, **fields WHERE pk [AND <field> IN from_] AND where AND
        guard`. 바뀐 행 수만 돌려준다. 테넌트 행은 `scoped_update`."""
        found = self.edge(edge)
        self._no_state_field(fields)
        condition = Q(pk=pk)
        if not isinstance(found.from_, _Any):
            condition &= Q(**{f"{self.field}__in": sorted(found.from_)})
        if found.where is not None:
            condition &= _resolve(found.where, now())
        if guard is not None:
            condition &= guard
        target = qs.filter(condition)
        values = {self.field: found.to, **fields}
        return update_rows(target, **values)

    def transition_or_raise(
        self,
        qs: models.QuerySet[Any] | models.Manager[Any],
        pk: object,
        edge: str,
        *,
        guard: Q | None = None,
        **fields: object,
    ) -> int:
        """`transition` 이 0행이면 다시 읽어 `NotFound`(행 없음)·`error`(지금 상태)를 올린다."""
        changed = self.transition(qs, pk, edge, guard=guard, **fields)
        if changed:
            return changed
        current = qs.filter(pk=pk).values_list(self.field, flat=True).first()
        if current is None:
            raise NotFound(f"{self.model.__name__} {pk} 이(가) 없다")
        raise self._illegal(str(current), edge)

    # --- 내보내기 ---

    def mirror(self, obj: models.Model, edge: str, **fields: object) -> None:
        """이미 쓴 전이를 메모리의 행에 옮긴다(DB 쓰기 없음) — 같은 행을 이어 쓰는 헬퍼용."""
        self._no_state_field(fields)
        setattr(obj, self.field, self.edge(edge).to)
        for name, value in fields.items():
            setattr(obj, name, value)

    def as_table(self) -> dict[str, object]:
        return {
            "model": self.model._meta.label,
            "field": self.field,
            "kinds": dict(sorted(self.kinds.items())),
            "initial": sorted(self.initial),
            "edges": {
                name: {
                    "from": "*" if isinstance(e.from_, _Any) else sorted(e.from_),
                    "to": e.to,
                    "manual": e.manual,
                }
                for name, e in sorted(self.edges.items())
            },
        }

    # --- 시작 검사 ---

    def problems(self) -> list[str]:
        """선언 오류 — 분류가 열거형과 다름, 모르는 상태·분류, 끝 상태에서 나가는 수동 아닌 간선."""
        found: list[str] = []
        column = self.model._meta.get_field(self.field)
        states = {str(value) for value, _ in getattr(column, "choices", None) or ()}
        if set(self.kinds) != states:
            found.append(
                f"kinds 가 열거형과 다르다(빠짐 {sorted(states - set(self.kinds))}, "
                f"남음 {sorted(set(self.kinds) - states)})"
            )
        found += [f"모르는 분류 {k}: {v}" for k, v in sorted(self.kinds.items()) if v not in KINDS]
        found += [f"initial 의 모르는 상태 {s}" for s in sorted(self.initial - states)]
        found += [f"imported 의 모르는 상태 {s}" for s in sorted(self.imported - states)]
        for name, e in sorted(self.edges.items()):
            if e.to not in states:
                found.append(f"간선 {name}: 모르는 도착 상태 {e.to}")
            if isinstance(e.from_, _Any):
                continue
            found += [f"간선 {name}: 모르는 출발 상태 {s}" for s in sorted(e.from_ - states)]
            ends = sorted(s for s in e.from_ if self.kinds.get(s) in TERMINAL)
            if ends and not e.manual:
                found.append(f"간선 {name}: 끝 상태 {ends} 에서 나간다(manual 아님)")
        return found


def _resolve(q: Q, at: datetime) -> Q:
    """`NOW` 자리표시를 시각으로 바꾼 사본."""
    copy = Q()
    copy.connector, copy.negated = q.connector, q.negated
    copy.children = [
        _resolve(child, at) if isinstance(child, Q) else _lookup(child, at) for child in q.children
    ]
    return copy


def _lookup(child: Any, at: datetime) -> tuple[str, object]:
    name, value = child
    return name, at if value is NOW else value
