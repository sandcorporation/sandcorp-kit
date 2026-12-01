"""데모(booking-settlement) 설정. 개발·시험 전용이며 운영에 쓰지 않는다."""

import os
import secrets

# 커밋된 비밀값을 두지 않는다. 환경변수가 없으면 프로세스마다 새로 만든다.
SECRET_KEY = os.environ.get("DJANGO_SECRET_KEY") or secrets.token_urlsafe(48)
DEBUG = False
ALLOWED_HOSTS = ["localhost", "127.0.0.1", "testserver"]

INSTALLED_APPS = [
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "sandcorp_kit.core",
]
MIDDLEWARE = ["django.middleware.common.CommonMiddleware"]
ROOT_URLCONF = "config.urls"
WSGI_APPLICATION = "config.wsgi.application"


def _database() -> dict[str, str]:
    engine = os.environ.get("DB_ENGINE", "sqlite")
    if engine == "sqlite":
        return {"ENGINE": "django.db.backends.sqlite3", "NAME": ":memory:"}
    backend = {"postgres": "postgresql", "mysql": "mysql"}[engine]
    return {
        "ENGINE": f"django.db.backends.{backend}",
        "NAME": os.environ.get("DB_NAME", "sandcorp_kit"),
        "USER": os.environ.get("DB_USER", ""),
        "PASSWORD": os.environ.get("DB_PASSWORD", ""),
        "HOST": os.environ.get("DB_HOST", "127.0.0.1"),
        "PORT": os.environ.get("DB_PORT", ""),
    }


DATABASES = {"default": _database()}
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
USE_TZ = True
TIME_ZONE = "Asia/Seoul"
LANGUAGE_CODE = "ko-kr"
