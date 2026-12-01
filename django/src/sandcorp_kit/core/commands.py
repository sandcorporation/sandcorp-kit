"""키트 관리 명령의 바탕 — 오류 경계 `cli`(spec/modules/core.md 「오류 계약표」).

명령 안에서 난 키트 오류와 설정 오류를 `errors.cli_exit` 로 바꾼다(종료 코드 1). 설정 오류는
운영 로그·알림도 남긴다. 명령이 직접 올린 `CommandError` 는 그대로 지나간다. 명령 하나가
운영 설정 스냅숏 범위(`ops_scope`) 하나다.
"""

from django.core.exceptions import ImproperlyConfigured
from django.core.management.base import BaseCommand

from sandcorp_kit.core.errors import KitError, cli_exit
from sandcorp_kit.core.ops import ops_scope


class KitCommand(BaseCommand):
    def execute(self, *args: object, **options: object) -> str | None:
        try:
            with ops_scope():
                return super().execute(*args, **options)
        except (KitError, ImproperlyConfigured) as error:
            raise cli_exit(error) from error
