"""옛 원화 칸·월 예산 표를 지운다 — 먼저 가드(`sandcorp_kit.usage.from_ai.drop_guard`).

가드는 이전이 끝났는지(`cost_usd` 가 비지 않음·`AiBudget` 마다 카운터)와 이전 뒤 옛 쓰기 흔적이 없는지
(옛 pending·`reserved ≠ 0`·옛 쓰기 지문)를 보고, 걸리면 아무것도 지우지 않고 멈춘다. 지문이 어긋나면
`UsageMigration` 을 `aborted` 로 적고 커밋한 뒤 멈춘다(그래서 `atomic = False`).
"""

from django.db import migrations

from sandcorp_kit.usage import from_ai


class Migration(migrations.Migration):
    atomic = False

    dependencies = [
        ("kit_ai", "0006_usage_link"),
        ("kit_usage", "0002_from_ai"),
    ]

    operations = [
        migrations.RunPython(from_ai.drop_guard, migrations.RunPython.noop),
        migrations.RemoveField(model_name="airun", name="cost_krw"),
        migrations.RemoveField(model_name="airun", name="reserved_krw"),
        migrations.DeleteModel(name="AiBudget"),
    ]
