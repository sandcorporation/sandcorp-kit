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


class ExternalIdentity(models.Model):
    """소셜 제공자 신원 하나(spec/modules/auth.md 「외부 신원」). 자동 병합 없음."""

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="kit_identities"
    )
    provider = models.CharField(max_length=32)
    # 카카오 회원번호, 네이버 `response.id`, 구글 `sub`.
    provider_sub = models.CharField(max_length=255)
    email = models.CharField(max_length=254, blank=True)
    email_verified = models.BooleanField(default=False)
    display_name = models.CharField(max_length=255, blank=True)
    linked_at = models.DateTimeField()

    class Meta:
        constraints = [  # noqa: RUF012 — Django Meta
            models.UniqueConstraint(
                fields=["provider", "provider_sub"], name="kit_auth_identity_unique"
            )
        ]

    def __str__(self) -> str:
        return f"{self.provider}:{self.user_id}"


class FederatedSubject(models.Model):
    """외부 토큰의 `(iss, sub)` → 내부 사용자. 다른 issuer 의 같은 `sub` 는 다른 사람."""

    iss = models.CharField(max_length=255)
    sub = models.CharField(max_length=255)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="kit_federated"
    )
    created_at = models.DateTimeField()

    class Meta:
        constraints = [  # noqa: RUF012 — Django Meta
            models.UniqueConstraint(fields=["iss", "sub"], name="kit_auth_federated_subject_unique")
        ]

    def __str__(self) -> str:
        return f"{self.iss}#{self.sub}"


class FederatedClient(models.Model):
    """사람 없는 클라이언트 토큰(`sub` = `client_id`)의 주인. 스코프는 서비스 역할 배정에서만."""

    iss = models.CharField(max_length=255)
    client_id = models.CharField(max_length=255)
    name = models.CharField(max_length=255, blank=True)
    active = models.BooleanField(default=True)

    class Meta:
        constraints = [  # noqa: RUF012 — Django Meta
            models.UniqueConstraint(
                fields=["iss", "client_id"], name="kit_auth_federated_client_unique"
            )
        ]

    def __str__(self) -> str:
        return f"{self.iss}#{self.client_id}"


class ClientRoleAssignment(models.Model):
    """클라이언트 주체의 테넌트별 서비스 역할(spec/modules/perm.md 「실효 스코프」)."""

    client = models.ForeignKey(FederatedClient, on_delete=models.CASCADE, related_name="roles")
    tenant = models.ForeignKey("kit_core.Tenant", on_delete=models.CASCADE, related_name="+")
    role = models.ForeignKey("kit_perm.Role", on_delete=models.CASCADE, related_name="+")
    granted_at = models.DateTimeField()

    class Meta:
        constraints = [  # noqa: RUF012 — Django Meta
            models.UniqueConstraint(
                fields=["client", "tenant", "role"], name="kit_auth_client_role_unique"
            )
        ]

    def __str__(self) -> str:
        return f"{self.client_id}@{self.tenant_id}:{self.role_id}"
