"""local 저장소 어댑터 — 계정 옵션 `ROOT` 폴더 아래 파일. 서명 주소는 키트 뷰(HMAC).

키는 `/` 로 나뉜 조각이고 조각은 `[A-Za-z0-9_-]` 만이다(`..`·빈 조각·절대 경로 거부) — 키가
`ROOT` 밖을 가리킬 수 없다. 쓰기는 같은 폴더의 임시 파일에 쓴 뒤 `os.replace`(반쯤 쓴 파일이
보이지 않는다). etag 는 (inode, 크기, mtime_ns) — 바이트가 바뀌면 달라진다.
"""

from __future__ import annotations

import os
import re
import tempfile
from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import BinaryIO, ClassVar

from sandcorp_kit.core.effects import guard_effect
from sandcorp_kit.core.errors import KitConfigError
from sandcorp_kit.storage.backends import CHUNK, ObjectMissing, Stat
from sandcorp_kit.storage.served import ServedByDjango

_PART = re.compile(r"[A-Za-z0-9_-]+")


def safe_key(key: str) -> tuple[str, ...]:
    parts = tuple(key.split("/"))
    if not parts or not all(_PART.fullmatch(p) for p in parts):
        raise ObjectMissing(key)  # 키 모양이 아니면 그런 객체는 없다
    return parts


class LocalStorage(ServedByDjango):
    name: ClassVar[str] = "local"
    fake: ClassVar[bool] = False
    required_options: ClassVar[frozenset[str]] = frozenset({"ROOT"})

    def _root(self) -> Path:
        root = self.option("ROOT")
        if not root:
            raise KitConfigError("storage.backend local: 계정 옵션 ROOT 가 없다")
        return Path(root)

    def _path(self, key: str) -> Path:
        return self._root().joinpath(*safe_key(key))

    def put(self, key: str, stream: Iterable[bytes], content_type: str) -> Stat:
        guard_effect("저장소 put")
        path = self._path(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".put-")
        try:
            with os.fdopen(fd, "wb") as out:
                for chunk in stream:
                    out.write(chunk)
            os.replace(tmp, path)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise
        return self.stat(key)

    def open(self, key: str) -> Iterator[bytes]:
        path = self._path(key)
        try:
            handle = path.open("rb")
        except FileNotFoundError:
            raise ObjectMissing(key) from None
        return self._chunks(handle)

    @staticmethod
    def _chunks(handle: BinaryIO) -> Iterator[bytes]:
        with handle:
            while chunk := handle.read(CHUNK):
                yield chunk

    def stat(self, key: str) -> Stat:
        try:
            st = self._path(key).stat()
        except FileNotFoundError:
            raise ObjectMissing(key) from None
        return Stat(st.st_size, f"{st.st_ino}-{st.st_size}-{st.st_mtime_ns}")

    def delete(self, key: str) -> None:
        guard_effect("저장소 delete")
        try:
            self._path(key).unlink(missing_ok=True)
        except ObjectMissing:
            return

    def copy(self, src: str, dst: str, *, if_match: str) -> None:
        raise NotImplementedError("local 은 server_copy 능력이 없다")

    def keys(self, prefix: str = "") -> Iterator[tuple[str, float]]:
        """(키, mtime) — 정리 명령(`kit_storage_sweep`)이 임시 키를 찾는다."""
        root = self._root()
        if not root.is_dir():
            return
        for path in root.rglob("*"):
            if path.is_file() and not path.name.startswith(".put-"):
                key = path.relative_to(root).as_posix()
                if key.startswith(prefix):
                    yield key, path.stat().st_mtime
