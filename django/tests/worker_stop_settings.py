"""`kit_worker` 종료 신호 시험의 자식 설정 — 코어·jobs 만 올린 가벼운 판(시작 CPU 를 줄인다).

DB 는 시험이 `STOP_DB` 로 준 SQLite 파일이다. pytest 는 이 모듈을 쓰지 않는다(`tests/settings.py`).
"""

import os

import django

SECRET_KEY = "worker-stop"
INSTALLED_APPS = [
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "sandcorp_kit.core",
    "sandcorp_kit.jobs",
    "tests.worker_stop_app.StopConfig",
]
DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": os.environ["STOP_DB"],
        "OPTIONS": {"timeout": 20},
    }
}
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
USE_TZ = True
SANDCORP_KIT = {
    "TENANCY": "single",
    "EMAIL_BACKEND": "django.core.mail.backends.console.EmailBackend",
}
if django.VERSION >= (6, 1):
    MAILERS = {"default": {"BACKEND": "sandcorp_kit.core.mail.GuardedBackend"}}
else:
    EMAIL_BACKEND = "sandcorp_kit.core.mail.GuardedBackend"
