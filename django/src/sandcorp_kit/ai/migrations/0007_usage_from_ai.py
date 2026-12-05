"""ai 의 원화 데이터를 USD 로 옮긴다(되돌릴 수 있다) — 멈춘 배포 전용(`sandcorp_kit.usage.from_ai`).

`kit_ai` 쪽 마이그레이션이라 `kit_usage` 는 `kit_ai` 에 기대지 않는다(`kit_usage` 만 깐 DB 에 나중에
`kit_ai` 를 더해도 이력이 어긋나지 않는다). 쓰기를 부분씩 커밋해 멈춘 뒤 이어 돌릴 수 있게
`atomic = False` 다.
"""

from django.db import migrations

from sandcorp_kit.usage import from_ai


class Migration(migrations.Migration):
    atomic = False

    dependencies = [
        ("kit_ai", "0006_usage_link"),
        ("kit_usage", "0001_initial"),
    ]

    operations = [migrations.RunPython(from_ai.forward, from_ai.backward)]
