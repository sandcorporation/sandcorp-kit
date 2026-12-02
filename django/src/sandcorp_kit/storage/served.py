"""Django 뷰가 바이트를 주고받는 어댑터의 바탕(local·fake) — 서명 주소는 `signing`."""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from typing import ClassVar

from sandcorp_kit.core.ext import Adapter
from sandcorp_kit.storage import signing
from sandcorp_kit.storage.backends import Method, PutLimits, Stat


class ServedByDjango(Adapter):
    """`signed_url` 이 키트의 `kit-storage-object` 뷰 주소를 낸다(계정 옵션 `SIGNING_KEY`)."""

    served_by_django: ClassVar[bool] = True

    def put(self, key: str, stream: Iterable[bytes], content_type: str) -> Stat:
        raise NotImplementedError

    def open(self, key: str) -> Iterator[bytes]:
        raise NotImplementedError

    def signing_key(self) -> str:
        return self.option("SIGNING_KEY")

    def signed_url(
        self,
        key: str,
        method: Method = "GET",
        expires: int = 300,
        filename: str | None = None,
        limits: PutLimits | None = None,
    ) -> str:
        return signing.sign(
            self.signing_key(), self.account.id, key, method, expires, filename, limits
        )

    def __repr__(self) -> str:  # 옵션(서명 비밀)을 내보이지 않는다
        return f"{type(self).__name__}(account={self.account.id!r})"
