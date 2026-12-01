"""데모 설정 + 앱 적재 때 틀린 등록을 하는 시험 앱(`registry_fault_app`)."""

from config.settings import *  # noqa: F403
from config.settings import INSTALLED_APPS

INSTALLED_APPS = [*INSTALLED_APPS, "tests.registry_fault_app.RegistryFaultApp"]
