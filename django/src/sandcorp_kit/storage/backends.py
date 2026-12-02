"""저장소 인터페이스(spec/modules/storage.md 「StorageBackend」).

어댑터는 Slot `storage.backend`(`storage/slots.py`) 뒤에 있다 — 해석은 `backend.resolve()`,
시험은 `backend.override(인스턴스)`. 어댑터: `local.LocalStorage`·`s3.S3Storage`·`fake.FakeStorage`.

키 모양·테넌트 접두어·PUT 을 임시 키에만 내는 규칙은 어댑터가 아니라 `storage.service` 가 지킨다
(어댑터는 받은 키를 그대로 쓴다).
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from typing import Literal, Protocol

# 능력(Slot `capabilities`): 참이면 `copy(src, dst, if_match=…)` 조건부 서버 복사가 된다
# (설정 `STORAGE["SERVER_COPY"]=True` 일 때만 쓴다).
SERVER_COPY = "server_copy"

Method = Literal["GET", "PUT"]
CHUNK = 64 * 1024


class ObjectMissing(LookupError):
    """그 키에 객체가 없다(어댑터 안쪽 — 서비스가 `NotFound` 로 바꾼다)."""


class CopyRefused(Exception):
    """조건부 복사의 조건(ETag·VersionId)이 맞지 않았다 — 검증 뒤 원본이 바뀌었다."""


@dataclass(frozen=True, slots=True)
class Stat:
    size: int
    etag: str  # 조건부 복사의 조건 — 어댑터마다 뜻이 다르다(바이트를 대표하는 값)


@dataclass(frozen=True, slots=True)
class PutLimits:
    """서명된 PUT 의 조건 — 서명에 들어간다(다른 형식·길이로 올리면 거부된다).

    `length` 는 올리기 시작 때 선언한 정확한 바이트 수다(상한은 purpose 정책이 먼저 본다)."""

    content_type: str
    length: int


class StorageBackend(Protocol):
    def put(self, key: str, stream: Iterable[bytes], content_type: str) -> Stat: ...

    def open(self, key: str) -> Iterator[bytes]:
        """객체 바이트를 청크로. 없으면 `ObjectMissing`."""
        ...

    def stat(self, key: str) -> Stat: ...

    def delete(self, key: str) -> None:
        """없어도 오류가 아니다(멱등)."""
        ...

    def signed_url(
        self,
        key: str,
        method: Method = "GET",
        expires: int = 300,
        filename: str | None = None,
        limits: PutLimits | None = None,
    ) -> str: ...

    def copy(self, src: str, dst: str, *, if_match: str) -> None:
        """`SERVER_COPY` 능력 — `src` 의 지금 `etag` 가 `if_match` 와 다르면 `CopyRefused`."""
        ...
