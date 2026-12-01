"""시험 앱 — `ready` 에서 `KIT_REGISTRY_FAULT` 모듈을 import 한다(앱 적재 때 틀린 등록 흉내).

`tests/registry_fault_settings.py` 가 설치한다. 서브프로세스 입구 시험(`manage.py`·WSGI)만 쓴다.
"""

import importlib
import os

from django.apps import AppConfig


class RegistryFaultApp(AppConfig):
    name = "tests.registry_fault_app"
    label = "kit_registry_fault"

    def ready(self) -> None:
        fault = os.environ.get("KIT_REGISTRY_FAULT")
        if fault:
            importlib.import_module(fault)
