"""`response_url` 검사(spec/modules/slack.md 「받기」) — 단추 눌림에 실려 오는 1회성 답 주소.

서명된 본문에 들어 있어도 이 주소로 우리가 서버에서 요청을 보내므로(열린 요청 막기) Slack 의
`hooks.slack.com` 만 받는다: `https`·그 호스트·기본 포트·사용자 정보 없음. 받을 때(receive)와
보낼 때(어댑터)에 같은 검사를 쓴다.
"""

from __future__ import annotations

from urllib.parse import urlsplit

HOST = "hooks.slack.com"
ORIGIN = f"https://{HOST}"


def problem(value: object) -> str | None:
    """Slack 이 준 `response_url` 이 아니면 이유 한 줄(맞으면 None)."""
    if not isinstance(value, str) or not value:
        return "문자열 주소여야 한다"
    if "\\" in value or any(ord(char) <= 32 or ord(char) == 127 for char in value):
        return "공백·제어 글자·역슬래시는 받지 않는다"
    try:
        parts = urlsplit(value)
        port = parts.port
    except ValueError:
        return "주소를 읽을 수 없다"
    if parts.scheme != "https" or parts.hostname != HOST:
        return f"{ORIGIN} 의 주소만 받는다"
    if port not in (None, 443) or parts.username or parts.password or not parts.path.strip("/"):
        return "기본 포트·사용자 정보 없음·경로 있음이어야 한다"
    return None
