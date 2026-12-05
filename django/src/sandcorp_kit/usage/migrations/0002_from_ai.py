"""ai 의 원화 데이터를 USD 로 옮긴다(되돌릴 수 있다) — 멈춘 배포 전용(`sandcorp_kit.usage.from_ai`).

`kit_ai` 가 설치돼 있을 때만 `kit_ai.0006` 뒤에 선다. 설치돼 있지 않으면 아무 일도 하지 않는다.
쓰기를 부분씩 커밋해 멈춘 뒤 이어 돌릴 수 있게 `atomic = False` 다.
"""

from django.apps import apps
from django.db import migrations

from sandcorp_kit.usage import from_ai

_AI = [("kit_ai", "0006_usage_link")] if apps.is_installed("sandcorp_kit.ai") else []


class Migration(migrations.Migration):
    atomic = False

    dependencies = [("kit_usage", "0001_initial"), *_AI]

    operations = [migrations.RunPython(from_ai.forward, from_ai.backward)]
