"""local 파기 원장 어댑터 — 계정 옵션 `ROOT` 폴더 아래 `_purge-ledger/<날짜>.jsonl` 에 덧붙인다.

고객이 지정한 폴더다(백업 경로·운영 DB 와 따로, 객체 잠금·추가 전용 마운트면 켠다). 쓰기는
`O_APPEND` 한 번에 줄 묶음을 쓰고 `fsync` 한다 — 반쯤 쓴 줄이 남지 않게 한 번에 쓴다.
"""

from __future__ import annotations

import os
from collections.abc import Iterator, Sequence
from datetime import datetime
from pathlib import Path
from typing import ClassVar

from sandcorp_kit.core.errors import KitConfigError
from sandcorp_kit.core.ext.adapter import Adapter
from sandcorp_kit.privacy.ledger import PREFIX, Entry, read_tree, tail_of_tree


class LocalLedger(Adapter):
    name: ClassVar[str] = "local"
    fake: ClassVar[bool] = False
    required_options: ClassVar[frozenset[str]] = frozenset({"ROOT"})

    def _root(self) -> Path:
        root = self.option("ROOT")
        if not root:
            raise KitConfigError("privacy.ledger local: 계정 옵션 ROOT 가 없다")
        return Path(root)

    def append(self, entries: Sequence[Entry]) -> None:
        folder = self._root() / PREFIX
        folder.mkdir(parents=True, exist_ok=True)
        by_day: dict[str, list[str]] = {}
        for entry in entries:
            by_day.setdefault(entry.purged_at[:10], []).append(entry.dumps())
        for day, lines in by_day.items():
            data = ("\n".join(lines) + "\n").encode()
            fd = os.open(folder / f"{day}.jsonl", os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
            try:
                os.write(fd, data)
                os.fsync(fd)
            finally:
                os.close(fd)

    def read(self, since: datetime | None = None) -> Iterator[Entry]:
        return read_tree(self._root(), since)

    def tail(self) -> str:
        return tail_of_tree(self._root())
