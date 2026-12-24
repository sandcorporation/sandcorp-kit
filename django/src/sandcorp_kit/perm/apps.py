from django.apps import AppConfig
from django.db.models.signals import post_migrate


class PermConfig(AppConfig):
    name = "sandcorp_kit.perm"
    label = "kit_perm"
    default_auto_field = "django.db.models.BigAutoField"

    def ready(self) -> None:
        from sandcorp_kit.perm.conf import declared_roles, invite_check, invite_days
        from sandcorp_kit.perm.sync import on_post_migrate

        declared_roles()  # 설정 오류를 시작할 때 드러낸다
        invite_days()
        invite_check()
        post_migrate.connect(on_post_migrate, sender=self, dispatch_uid="kit_perm.sync_roles")
