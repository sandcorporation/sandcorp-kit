"""세션 로그인 모델 — 실패 잠금·TOTP·비밀번호 재설정 링크."""

from typing import ClassVar

from django.conf import settings
from django.db import models

from sandcorp_kit.core.dbfields import ExactCharField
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
    provider_sub = ExactCharField(max_length=255)
    # 설정 OIDC 제공자만: 연결할 때 검증한 ID 토큰의 `iss`. 같은 이름 아래 발급자를 바꿔도 옛 연결을
    # 새 발급자의 같은 `sub` 가 물려받지 못하게 한다. 프리셋(구글·카카오·네이버)은 빈 값.
    issuer = models.CharField(max_length=512, blank=True, default="", db_default="")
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

    # 외부 식별자 — MySQL 에서도 대소문자·끝 공백까지 그대로 비교한다(#138).
    iss = ExactCharField(max_length=255)
    sub = ExactCharField(max_length=255)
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

    iss = ExactCharField(max_length=255)
    client_id = ExactCharField(max_length=255)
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


# ── 인가 서버(spec/modules/auth.md 「인가 서버」) ──────────────────────────────


class OAuthClient(models.Model):
    """인가 서버의 클라이언트. CIMD 클라이언트는 `client_id` 가 메타데이터 문서 주소다."""

    class Type(models.TextChoices):
        CONFIDENTIAL = "confidential"
        PUBLIC = "public"

    # 유일성은 Meta 제약으로 — 필드 `unique=True` 면 MySQL 이 max_length > 255 경고(mysql.W003).
    # utf8mb4 512자 = 2,048바이트로 InnoDB 색인 한도(3,072) 안이다.
    client_id = ExactCharField(max_length=512)
    name = models.CharField(max_length=255, blank=True)
    # Django 비밀번호 해시. 공개 클라이언트는 빈 값.
    secret_hash = models.CharField(max_length=255, blank=True)
    type = models.CharField(max_length=16, choices=Type.choices, default=Type.CONFIDENTIAL)
    redirect_uris = models.JSONField(default=list)
    allowed_scopes = models.JSONField(default=list)
    metadata_url = models.CharField(max_length=512, blank=True)
    # 메타데이터 문서를 다시 받을 시각(HTTP 캐시 헤더, 최대 24시간).
    metadata_expires_at = models.DateTimeField(null=True, blank=True)
    first_party = models.BooleanField(default=False)
    id_token_signed_response_alg = models.CharField(max_length=16, default="RS256")
    active = models.BooleanField(default=True)
    created_at = models.DateTimeField()

    kit_fields: ClassVar[FieldRules] = {"secret_hash": FieldRule(secret=True)}

    class Meta:
        constraints = [  # noqa: RUF012 — Django Meta
            models.UniqueConstraint(fields=["client_id"], name="kit_auth_client_id_unique")
        ]

    def __str__(self) -> str:
        return self.name or self.client_id


class AuthorizationCode(models.Model):
    code_hash = models.CharField(max_length=64, unique=True)
    client = models.ForeignKey(OAuthClient, on_delete=models.CASCADE, related_name="+")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+")
    tenant = models.ForeignKey("kit_core.Tenant", on_delete=models.CASCADE, related_name="+")
    redirect_uri = models.CharField(max_length=1024)
    scope = models.TextField()
    resource = models.CharField(max_length=512)
    nonce = models.CharField(max_length=255, blank=True)
    code_challenge = models.CharField(max_length=128)
    auth_time = models.BigIntegerField()
    # 발급 때 읽은 grant 판. 교환 때 현재 판과 다르면(그 사이 회수) 거부한다.
    grant_version = models.BigIntegerField()
    expires_at = models.DateTimeField()
    used_at = models.DateTimeField(null=True, blank=True)

    kit_fields: ClassVar[FieldRules] = {"code_hash": FieldRule(secret=True)}

    def __str__(self) -> str:
        return f"code:{self.client_id}:{self.user_id}"


class Consent(models.Model):
    """사용자가 (클라이언트, 테넌트)에 준 스코프. 철회하면 `revoked_at`."""

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+")
    client = models.ForeignKey(OAuthClient, on_delete=models.CASCADE, related_name="consents")
    tenant = models.ForeignKey("kit_core.Tenant", on_delete=models.CASCADE, related_name="+")
    scopes = models.JSONField(default=list)
    granted_at = models.DateTimeField()
    revoked_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [  # noqa: RUF012 — Django Meta
            models.UniqueConstraint(
                fields=["user", "client", "tenant"], name="kit_auth_consent_unique"
            )
        ]

    def __str__(self) -> str:
        return f"consent:{self.user_id}:{self.client_id}@{self.tenant_id}"


class RefreshTokenFamily(models.Model):
    """한 번의 인가에서 이어지는 리프레시 토큰들. 재사용을 보면 패밀리째 폐기한다."""

    client = models.ForeignKey(OAuthClient, on_delete=models.CASCADE, related_name="+")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+")
    tenant = models.ForeignKey("kit_core.Tenant", on_delete=models.CASCADE, related_name="+")
    scope = models.TextField()
    resource = models.CharField(max_length=512)
    auth_time = models.BigIntegerField()
    created_at = models.DateTimeField()
    revoked_at = models.DateTimeField(null=True, blank=True)
    revoke_reason = models.CharField(max_length=32, blank=True)

    def __str__(self) -> str:
        return f"family:{self.pk}"


class RefreshToken(models.Model):
    family = models.ForeignKey(RefreshTokenFamily, on_delete=models.CASCADE, related_name="tokens")
    token_hash = models.CharField(max_length=64, unique=True)
    expires_at = models.DateTimeField()
    used_at = models.DateTimeField(null=True, blank=True)

    kit_fields: ClassVar[FieldRules] = {"token_hash": FieldRule(secret=True)}

    def __str__(self) -> str:
        return f"refresh:{self.family_id}"


class SigningKey(models.Model):
    """서명 키. 알고리즘마다 활성 1개. 회전한 옛 키는 JWKS 에 남고, 회수한 키는 즉시 빠진다."""

    class Status(models.TextChoices):
        ACTIVE = "active"
        RETIRED = "retired"
        REVOKED = "revoked"

    kid = models.CharField(max_length=64, unique=True)
    alg = models.CharField(max_length=16)
    # PEM 을 `KEY_ENCRYPTION_KEY` 로 암호화한 값. 내보내는 API 없음.
    private_key_encrypted = models.TextField()
    public_jwk = models.JSONField()
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.ACTIVE)
    created_at = models.DateTimeField()
    revoked_at = models.DateTimeField(null=True, blank=True)

    kit_fields: ClassVar[FieldRules] = {"private_key_encrypted": FieldRule(secret=True)}

    def __str__(self) -> str:
        return f"{self.alg}:{self.kid}"


class GrantVersion(models.Model):
    """(사용자, 클라이언트, 테넌트) 회수 판. 토큰 `gv` 가 이보다 낮으면 거부한다.

    발급과 회수는 이 행을 `SELECT … FOR UPDATE` 로 잠가 직렬화한다.
    """

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+")
    client = models.ForeignKey(OAuthClient, on_delete=models.CASCADE, related_name="+")
    tenant = models.ForeignKey("kit_core.Tenant", on_delete=models.CASCADE, related_name="+")
    version = models.BigIntegerField(default=1)

    class Meta:
        constraints = [  # noqa: RUF012 — Django Meta
            models.UniqueConstraint(
                fields=["user", "client", "tenant"], name="kit_auth_grant_version_unique"
            )
        ]

    def __str__(self) -> str:
        return f"gv:{self.user_id}:{self.client_id}@{self.tenant_id}={self.version}"
