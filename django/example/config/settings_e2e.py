"""브라우저 시나리오(e2e)용 설정 — `web/e2e/serve-django.sh` 만 쓴다.

운영 설정(`settings.py`)은 그대로 두고 비밀번호 해시만 싸게 한다. 시나리오마다 로그인하므로
기본 해시(PBKDF2)는 로그인 한 번에 CPU 0.25초쯤 들어 131건 시나리오의 4분의 1을 차지했다.
"""

from .settings import *  # noqa: F403

PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]
