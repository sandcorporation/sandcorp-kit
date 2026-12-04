"""리다이렉트 대상(`next`·`return_to` …) 검사 — 키트 안에서 바깥이 준 이동 대상을 따르기 전에
거치는 곳은 이 함수 하나다(spec/modules/core.md 「리다이렉트 대상」, 벡터
`vectors/core/safe-next.json`).

같은 사이트의 상대 경로(`/…`)만 받는다. 아래는 모두 거부하고 `default` 를 돌려준다.

- 스킴·호스트가 있는 값, `//` 로 시작하는 값.
- 백슬래시가 든 값(브라우저가 `\\` 를 `/` 로 읽어 `/\\host` 가 `//host` 가 된다).
- 제어 문자(탭·개행은 브라우저가 지워서 `/<탭>/host` 가 `//host` 가 된다)와 앞뒤 공백.
"""

from __future__ import annotations

from django.utils.http import url_has_allowed_host_and_scheme


def safe_next(value: object, default: str = "/") -> str:
    """`value` 가 안전한 같은 사이트 상대 경로면 그대로, 아니면 `default`."""
    if not isinstance(value, str) or not value.startswith("/") or value.startswith("//"):
        return default
    if value != value.strip() or "\\" in value:
        return default
    if any(ord(ch) < 0x20 or 0x7F <= ord(ch) <= 0x9F for ch in value):
        return default
    # 호스트 허용 목록을 비워 두면 호스트가 있는 주소는 모두 거부된다 — 마지막 안전망.
    if not url_has_allowed_host_and_scheme(value, allowed_hosts=None):
        return default
    return value
