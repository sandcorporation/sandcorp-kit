"""키트 시험 설정 — 데모 설정에 시험 전용 앱(`tests.kit_testapp`, 키트 도구의 시험 모델)을 더한다.

pytest·mypy 만 이 모듈을 쓴다. 데모 실행(`example/manage.py`)·납품 묶음은 `config.settings`.
"""

from config.settings import *  # noqa: F403
from config.settings import INSTALLED_APPS as _DEMO_APPS

INSTALLED_APPS = [*_DEMO_APPS, "tests.kit_testapp"]
# `live_server` 를 쓰는 시험이 있다 — 정적 파일 처리기가 빈 값을 받으면 모든 요청이 500 이다.
STATIC_URL = "/static/"
