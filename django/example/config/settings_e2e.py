"""브라우저 시나리오(e2e) 전용 설정 — 운영·개발에 쓰지 않는다. `web/e2e/serve-django.sh` 만 쓴다.

비밀번호 해시를 MD5 로 바꾼다. 시나리오마다 로그인하므로 기본 해시(PBKDF2)는 로그인 한 번에 CPU
0.25초쯤 들어 131건 시나리오의 4분의 1을 차지했다. 약한 해시가 다른 곳에 새지 않게
`serve-django.sh` 가 켜는 `KIT_E2E=1` 이 없으면 import 에서 멈춘다.
운영 설정은 `settings.py` 그대로.
"""

import os

from django.core.exceptions import ImproperlyConfigured

if os.environ.get("KIT_E2E") != "1":
    raise ImproperlyConfigured(
        "config.settings_e2e 는 브라우저 시나리오 전용이다(MD5 비밀번호 해시) — "
        "`web/e2e/serve-django.sh` 가 KIT_E2E=1 로 띄울 때만 쓴다."
    )

from .settings import *  # noqa: F403

PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]

# 파일 DB 의 쓰기마다 디스크 동기화(fsync)를 기다리지 않는다 — 로그인·감사·세션 쓰기가 시나리오마다
# 여럿이다. 시험마다 새로 만드는 일회용 DB 라 전원이 나가도 잃을 것이 없다.
# 트랜잭션 방식은 settings.py 와 같다.
DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": os.environ.get("DB_NAME", ":memory:"),
        "OPTIONS": {
            "transaction_mode": "IMMEDIATE",
            "timeout": 20,
            "init_command": "PRAGMA synchronous=OFF; PRAGMA journal_mode=MEMORY",
        },
    }
}
