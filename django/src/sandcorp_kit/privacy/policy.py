"""privacy 가 코어에 설치하는 개인정보 정책(`core.fields.PiiPolicy`) — 마스킹·AI 입력·조회 기록."""

from __future__ import annotations

from collections.abc import Sequence

from django.db import models

from sandcorp_kit.core.fields import PiiPolicy
from sandcorp_kit.core.logs import pii_names
from sandcorp_kit.core.principal import Principal
from sandcorp_kit.privacy import access, masking
from sandcorp_kit.privacy.models import AccessLog


class Policy:
    def mask(self, kind: str, value: object) -> object:
        return masking.mask(kind, value)

    def scrub_input(self, value: object) -> object:
        return masking.scrub(value, pii_names())

    def is_masked(self, value: object) -> bool:
        return masking.looks_masked(value)

    def on_export(
        self,
        principal: Principal,
        model: type[models.Model],
        *,
        count: int,
        fields: Sequence[str],
        reveal: bool,
        reason: str | None,
        action: str,
    ) -> None:
        from sandcorp_kit.privacy import reveal as reveal_mod

        reveal_mod.on_export(
            principal,
            model,
            count=count,
            pii_fields=fields,
            reveal_raw=reveal,
            reason=reason,
            action=action,
        )

    def check_held(self, principal: Principal, instance: models.Model) -> None:
        from sandcorp_kit.privacy import retention

        retention.check_held(principal, instance)

    def on_read(
        self,
        principal: Principal,
        model: type[models.Model],
        fields: Sequence[str],
        count: int,
        *,
        target_id: object = "",
    ) -> None:
        access.record(
            AccessLog.Action.VIEW,
            target_type=model._meta.label,
            target_id=target_id,
            count=count,
            detail={"fields": list(fields)},
            principal=principal,
        )


POLICY: PiiPolicy = Policy()
