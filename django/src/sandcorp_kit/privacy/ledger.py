"""파기 원장 `PurgeLedger`(spec/modules/privacy.md 「파기 원장」) — DB 밖, 추가 전용.

줄 하나가 파기한 정보주체 행 하나다. 개인정보 원문은 없다(내부 기본 키만).

    {"id": ULID, "tenant": <테넌트 id>, "model": "app.Model", "pk": "<기본 키>",
     "policy": "<정책 이름>", "action": "delete|anonymize|archive", "purged_at": ISO,
     "files": ["<저장소 키>", …], "values": {열: 묘비 값},
     "links": [{"model", "pk", "action", "values"}, …],
     "holds": [{"model", "pk", "basis", "until"}, …]}

`links`·`values`·`holds` 는 설계의 줄 모양에 더한 열이다 — 딸린 행(`subject_links`)과 익명화 값,
법정 보관 표지(어느 행을 무슨 근거로 언제까지)를 복원 뒤 다시 그대로 적용하려면 알아야 한다.
`values` 는 묘비(「파기됨」 같은 상수)뿐이고 개인정보가 아니다(정책 작성자가 지킨다).
만료 파기 줄(`release_holds`)은 `model`·`pk` 가 보관 행이고 `policy` 는 처음 파기한 정책 그대로다.

어댑터 인터페이스는 `Ledger`. `read_tree`·`tail_of_tree` 는 폴더 모양 원장(`local`)을 어댑터 없이
읽는 길이다 — `reapply-purges --ledger <폴더>` 가 쓴다.
"""

from __future__ import annotations

import json
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Protocol

PREFIX = "_purge-ledger"


@dataclass(frozen=True, slots=True)
class Link:
    """딸린 행 하나의 파기 — `delete` 는 행 삭제, `scrub` 은 `fields` 열을 비운다."""

    model: str
    pk: str
    action: str  # delete | scrub
    values: Mapping[str, object] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class Hold:
    """법정 보관 표지 하나 — `until`(ISO)까지 `model`·`pk` 행을 파기하지 않고 둔다."""

    model: str
    pk: str
    basis: str
    until: str


@dataclass(frozen=True, slots=True)
class Entry:
    id: str
    tenant: str
    model: str
    pk: str
    policy: str
    action: str
    purged_at: str
    files: tuple[str, ...] = ()
    links: tuple[Link, ...] = ()
    values: Mapping[str, object] = field(default_factory=dict)
    holds: tuple[Hold, ...] = ()

    def dumps(self) -> str:
        return json.dumps(asdict(self), ensure_ascii=False, separators=(",", ":"))

    @classmethod
    def loads(cls, line: str) -> Entry:
        raw = json.loads(line)
        return cls(
            id=raw["id"],
            tenant=raw["tenant"],
            model=raw["model"],
            pk=raw["pk"],
            policy=raw["policy"],
            action=raw["action"],
            purged_at=raw["purged_at"],
            files=tuple(raw.get("files", ())),
            values=dict(raw.get("values", {})),
            links=tuple(
                Link(x["model"], x["pk"], x["action"], dict(x.get("values", {})))
                for x in raw.get("links", ())
            ),
            holds=tuple(
                Hold(x["model"], x["pk"], x["basis"], x["until"]) for x in raw.get("holds", ())
            ),
        )


class Ledger(Protocol):
    def append(self, entries: Sequence[Entry]) -> None:
        """줄을 덧붙인다(디스크에 닿은 뒤 돌아온다). 실패하면 올린다 — 파기는 중단된다."""
        ...

    def read(self, since: datetime | None = None) -> Iterator[Entry]:
        """`purged_at >= since` 인 줄을 쓰인 차례로."""
        ...

    def tail(self) -> str:
        """마지막 줄의 id. 비었으면 빈 문자열."""
        ...


def read_tree(root: Path, since: datetime | None = None) -> Iterator[Entry]:
    folder = root / PREFIX
    if not folder.is_dir():
        return
    for path in sorted(folder.glob("*.jsonl")):
        with path.open(encoding="utf-8") as handle:
            for line in handle:
                if not line.strip():
                    continue
                entry = Entry.loads(line)
                if since is None or datetime.fromisoformat(entry.purged_at) >= since:
                    yield entry


def tail_of_tree(root: Path) -> str:
    last = ""
    for entry in read_tree(root):
        last = max(last, entry.id)
    return last
