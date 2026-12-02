"""purpose 정책 — 허용 형식·최대 크기·스코프·보관 기간(spec/modules/storage.md 「purpose」).

앱이 `ready()`(또는 모듈 최상위)에서 `purpose(...)` 로 등록한다. 이름은 키 조각이 되므로
`[a-z][a-z0-9_]*` 이고 `_incoming` 은 쓸 수 없다.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import timedelta

from sandcorp_kit.core.errors import KitConfigError
from sandcorp_kit.core.ext.registry import Registry
from sandcorp_kit.core.scopes import is_scope

_NAME = re.compile(r"[a-z][a-z0-9_]{0,62}")


@dataclass(frozen=True, slots=True)
class Purpose:
    name: str
    max_size: int
    content_types: frozenset[str]
    write_scope: str  # 올리기·지우기
    read_scope: str  # 내려받기 주소
    retain: timedelta | None = None  # ready 뒤 보관 기간(`retain_until`) — 파기는 M13


def _validate(name: str, value: Purpose) -> None:
    if not _NAME.fullmatch(name) or name != value.name:
        raise KitConfigError(f"purpose 이름은 [a-z][a-z0-9_]*: {name!r}")
    if value.max_size <= 0 or not value.content_types:
        raise KitConfigError(f"purpose {name}: max_size·content_types 가 필요하다")
    for scope in (value.write_scope, value.read_scope):
        if not is_scope(scope):
            raise KitConfigError(f"purpose {name}: 구체 스코프가 아니다 {scope!r}")


PURPOSES: Registry[str, Purpose] = Registry("storage.purposes", validate=_validate)


def purpose(
    name: str,
    *,
    max_size: int,
    content_types: tuple[str, ...] | frozenset[str],
    write_scope: str,
    read_scope: str,
    retain: timedelta | None = None,
) -> Purpose:
    value = Purpose(name, max_size, frozenset(content_types), write_scope, read_scope, retain)
    return PURPOSES.register(name, value)


def registered(name: str) -> Purpose | None:
    return PURPOSES.get(name)
