"""역할 선언 `SANDCORP_KIT["PERM"]["ROLES"]`(spec/modules/perm.md 「역할 선언」).

```python
SANDCORP_KIT = {"PERM": {"ROLES": {
    "admin": {"name": "관리자", "scopes": ["role.*", "member.manage", "audit.read", "booking.*"]},
    "staff": {"name": "직원", "scopes": ["booking.read", "booking.update"]},
}}}
```

- 기본 역할 넷(`owner`·`admin`·`staff`·`viewer`)은 언제나 있다(`system`).
  선언은 이름·스코프를 바꾼다.
- `owner` 의 스코프는 `*` 로 고정이다(다르게 선언하면 설정 오류).
- 다른 키는 전역 역할(`tenant=null`, `system=False`)이 된다.

초대 링크는 `PERM["INVITE_DAYS"]`(기한, 기본 7)·`PERM["INVITE_CHECK"]`(앱의 거절, 함수 경로).
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import cast

from django.core.exceptions import ImproperlyConfigured
from django.utils.module_loading import import_string

from sandcorp_kit.core.conf import kit_settings
from sandcorp_kit.core.scopes import ALL, invalid_patterns, normalize

OWNER = "owner"
SYSTEM_KEYS = ("owner", "admin", "staff", "viewer")
KEY = re.compile(r"[a-z][a-z0-9_]{0,62}")

# 키트 자신이 쓰는 스코프.
ROLE_READ = "role.read"
ROLE_MANAGE = "role.manage"
MEMBER_MANAGE = "member.manage"


@dataclass(frozen=True, slots=True)
class RoleSpec:
    key: str
    name: str
    scopes: frozenset[str]

    @property
    def system(self) -> bool:
        return self.key in SYSTEM_KEYS


_DEFAULTS: dict[str, tuple[str, tuple[str, ...]]] = {
    "owner": ("소유자", (ALL,)),
    "admin": ("관리자", (ROLE_READ, ROLE_MANAGE, MEMBER_MANAGE, "audit.read")),
    "staff": ("직원", ()),
    "viewer": ("열람자", ()),
}


INVITE_DAYS = 7


def _perm_settings() -> Mapping[str, object]:
    return cast(Mapping[str, object], kit_settings().get("PERM", {}))


def invite_days() -> int:
    """초대 링크의 기한(일) — `PERM["INVITE_DAYS"]`, 기본 7."""
    days = _perm_settings().get("INVITE_DAYS", INVITE_DAYS)
    if not isinstance(days, int) or isinstance(days, bool) or days < 1:
        raise ImproperlyConfigured("PERM['INVITE_DAYS']: 1 이상의 정수")
    return days


def invite_check() -> Callable[..., object] | None:
    """받기 직전에 부르는 앱의 거절 — `PERM["INVITE_CHECK"]` 의 함수 경로. 없으면 None."""
    path = _perm_settings().get("INVITE_CHECK")
    if path is None:
        return None
    try:
        found = import_string(str(path))
    except ImportError as error:
        raise ImproperlyConfigured(f"PERM['INVITE_CHECK']: 부를 수 없다 {path!r}") from error
    if not callable(found):
        raise ImproperlyConfigured(f"PERM['INVITE_CHECK']: 함수가 아니다 {path!r}")
    return cast(Callable[..., object], found)


def declared_roles() -> dict[str, RoleSpec]:
    """키 → 선언. 기본 역할 넷이 먼저, 나머지는 선언 순서."""
    raw = cast(Mapping[str, Mapping[str, object]], _perm_settings().get("ROLES", {}))
    specs: dict[str, RoleSpec] = {}
    for key in (*SYSTEM_KEYS, *(k for k in raw if k not in SYSTEM_KEYS)):
        name, scopes = _DEFAULTS.get(key, (key, ()))
        entry = raw.get(key, {})
        name = str(entry.get("name", name))
        scopes = tuple(cast(list[str], entry.get("scopes", list(scopes))))
        if not KEY.fullmatch(key):
            raise ImproperlyConfigured(f"PERM.ROLES: 역할 키가 틀렸다 {key!r}")
        if bad := invalid_patterns(scopes):
            raise ImproperlyConfigured(f"PERM.ROLES[{key!r}]: 틀린 스코프 {bad}")
        if key == OWNER and set(scopes) != {ALL}:
            raise ImproperlyConfigured("PERM.ROLES['owner']: owner 의 스코프는 ['*'] 로 고정이다")
        specs[key] = RoleSpec(key, name, normalize(scopes))
    return specs
