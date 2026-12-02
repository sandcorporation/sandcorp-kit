"""fake 저장소 어댑터 — 시험·데모용(원칙 「외부 연동마다 가짜」).

바이트는 프로세스 메모리 `STORE`(계정 ID, 키)에 둔다 — 경계가 해석마다 새로 만든 인스턴스끼리도
같은 객체를 본다. 서명 주소는 local 과 같은 키트 뷰(`served.ServedByDjango`).

시험 고리: `on_chunk(key, n)` 은 `open` 이 n 번째 청크를 내준 **뒤** 불린다(경합 시험 — 읽는 도중
임시 객체를 바꾼다). `chunk` 는 청크 크기. 조건부 복사(`SERVER_COPY`)를 흉내 낸다: etag 는 지금
바이트의 sha256 이라 원본이 바뀌면 `if_match` 가 틀린다.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable, Iterable, Iterator, Mapping
from typing import ClassVar

from sandcorp_kit.core.effects import guard_effect
from sandcorp_kit.core.ext import AccountRef
from sandcorp_kit.storage.backends import CHUNK, SERVER_COPY, CopyRefused, ObjectMissing, Stat
from sandcorp_kit.storage.served import ServedByDjango

FAKE_ACCOUNT = AccountRef("storage.backend", "fake", "default", "default")

# (계정 ID, 키) → (바이트, 형식)
STORE: dict[tuple[str, str], tuple[bytes, str]] = {}


def _stat(data: bytes) -> Stat:
    return Stat(len(data), hashlib.sha256(data).hexdigest())


class FakeStorage(ServedByDjango):
    name: ClassVar[str] = "fake"
    fake: ClassVar[bool] = True
    capabilities: ClassVar[frozenset[str]] = frozenset({SERVER_COPY})

    def __init__(
        self,
        options: Mapping[str, object] | None = None,
        *,
        account: AccountRef = FAKE_ACCOUNT,
        chunk: int = CHUNK,
        on_chunk: Callable[[str, int], None] | None = None,
        on_copy: Callable[[str, str], None] | None = None,
    ) -> None:
        super().__init__(options or {}, account=account)
        self.chunk = chunk
        self.on_chunk = on_chunk
        self.on_copy = on_copy

    def _at(self, key: str) -> tuple[str, str]:
        return (self.account.id, key)

    def put(self, key: str, stream: Iterable[bytes], content_type: str) -> Stat:
        guard_effect("저장소 put")
        data = b"".join(stream)
        STORE[self._at(key)] = (data, content_type)
        return _stat(data)

    def open(self, key: str) -> Iterator[bytes]:
        found = STORE.get(self._at(key))
        if found is None:
            raise ObjectMissing(key)
        return self._chunks(key, found[0])

    def _chunks(self, key: str, data: bytes) -> Iterator[bytes]:
        for n, start in enumerate(range(0, len(data), self.chunk), start=1):
            yield data[start : start + self.chunk]
            if self.on_chunk is not None:
                self.on_chunk(key, n)

    def stat(self, key: str) -> Stat:
        found = STORE.get(self._at(key))
        if found is None:
            raise ObjectMissing(key)
        return _stat(found[0])

    def content_type(self, key: str) -> str:
        found = STORE.get(self._at(key))
        if found is None:
            raise ObjectMissing(key)
        return found[1]

    def delete(self, key: str) -> None:
        guard_effect("저장소 delete")
        STORE.pop(self._at(key), None)

    def copy(self, src: str, dst: str, *, if_match: str) -> None:
        guard_effect("저장소 copy")
        if self.on_copy is not None:
            self.on_copy(src, dst)
        found = STORE.get(self._at(src))
        if found is None:
            raise ObjectMissing(src)
        if _stat(found[0]).etag != if_match:
            raise CopyRefused(src)
        STORE[self._at(dst)] = found

    # --- 시험 도우미 ---

    def write(self, key: str, data: bytes, content_type: str = "application/octet-stream") -> None:
        """서명 주소를 거치지 않고 바이트를 둔다(올리는 사람 흉내·덮어쓰기 경합)."""
        STORE[self._at(key)] = (data, content_type)

    def read(self, key: str) -> bytes | None:
        found = STORE.get(self._at(key))
        return None if found is None else found[0]

    def keys(self) -> list[str]:
        return sorted(k for (account, k) in STORE if account == self.account.id)
