"""세션 로그인 모델 — 실패 잠금·TOTP·비밀번호 재설정 링크."""

from typing import ClassVar

from django.conf import settings
from django.db import models

from sandcorp_kit.core.fields import FieldRule, FieldRules


class LoginFailure(models.Model):
    """로그인 실패 한 건. `key` 는 정규화한 아이디의 해시(없는 아이디도 같은 길로 센다)."""

    key = models.CharField(max_length=64, db_index=True)
    at = models.DateTimeField(db_index=True)

    def __str__(self) -> str:
        return f"{self.key[:8]}@{self.at:%Y-%m-%dT%H:%M}"


class TotpDevice(models.Model):
    user = models.OneToOneField(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="kit_totp"
    )
    # 공유 비밀(base32)을 `KEY_ENCRYPTION_KEY` 로 암호화한 값.
    secret_encrypted = models.TextField()
    confirmed = models.BooleanField(default=False)
    # 마지막으로 받은 30초 칸 — 같은 칸 코드를 다시 받지 않는다.
    last_step = models.BigIntegerField(default=-1)

    kit_fields: ClassVar[FieldRules] = {"secret_encrypted": FieldRule(secret=True)}

    def __str__(self) -> str:
        return f"totp:{self.user_id}"


class PasswordResetToken(models.Model):
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+")
    token_hash = models.CharField(max_length=64, unique=True)
    expires_at = models.DateTimeField()
    used_at = models.DateTimeField(null=True, blank=True)

    kit_fields: ClassVar[FieldRules] = {"token_hash": FieldRule(secret=True)}

    def __str__(self) -> str:
        return f"reset:{self.user_id}"
