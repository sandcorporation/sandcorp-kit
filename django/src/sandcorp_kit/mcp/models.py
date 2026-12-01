"""`kit_mcp` 모델 — 쓴 `confirm_token`(1회 사용)."""

from django.db import models


class UsedConfirmToken(models.Model):
    """쓴 확인 토큰의 `jti`. 만료 뒤에는 지워도 된다(그 토큰은 시각 검사에서 이미 떨어진다)."""

    jti = models.CharField(primary_key=True, max_length=32)
    used_at = models.DateTimeField()
    expires_at = models.DateTimeField(db_index=True)

    class Meta:
        app_label = "kit_mcp"

    def __str__(self) -> str:
        return self.jti
