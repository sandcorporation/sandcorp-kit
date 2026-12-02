"""fake 파기 원장 어댑터 — 시험·데모용. 줄은 프로세스 메모리 `LINES` 에 둔다."""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from datetime import datetime
from typing import ClassVar

from sandcorp_kit.core.ext.adapter import Adapter
from sandcorp_kit.privacy.ledger import Entry

LINES: list[Entry] = []


class FakeLedger(Adapter):
    name: ClassVar[str] = "fake"
    fake: ClassVar[bool] = True
    # 시험 고리: 참이면 `append` 가 실패한다(「원장 쓰기 실패 시 파기 중단」).
    fail: ClassVar[bool] = False

    def append(self, entries: Sequence[Entry]) -> None:
        if FakeLedger.fail:
            raise OSError("원장 쓰기 실패(시험)")
        LINES.extend(entries)

    def read(self, since: datetime | None = None) -> Iterator[Entry]:
        for entry in list(LINES):
            if since is None or datetime.fromisoformat(entry.purged_at) >= since:
                yield entry

    def tail(self) -> str:
        return max((e.id for e in LINES), default="")
