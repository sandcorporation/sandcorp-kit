"""`KitFileField` — 앱 모델이 `StoredFile` 을 가리키는 칸(Django `FileField` 와 별개).

`ForeignKey("kit_storage.StoredFile")` 에 purpose 를 붙인다. 저장 전 검증(`validate`·
`full_clean`)과 `attach` 는 파일이 ready 이고 purpose 가 같아야 받는다. 교차 테넌트 FK 는
`TenantScoped.save` 가 막는다.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from django.core.exceptions import ValidationError
from django.db import models

from sandcorp_kit.core.principal import Principal

if TYPE_CHECKING:
    from sandcorp_kit.storage.models import StoredFile


class KitFileField(models.ForeignKey):  # type: ignore[type-arg]  # FK 제네릭은 django-stubs 몫
    def __init__(self, purpose: str = "", **kwargs: Any) -> None:  # Any: ForeignKey 인자 그대로
        kwargs.setdefault("on_delete", models.PROTECT)
        kwargs.setdefault("related_name", "+")
        kwargs.pop("to", None)
        self.purpose = purpose
        super().__init__("kit_storage.StoredFile", **kwargs)

    def deconstruct(self) -> Any:  # Any: Django deconstruct 튜플
        name, path, args, kwargs = super().deconstruct()
        kwargs["purpose"] = self.purpose
        kwargs.pop("to", None)
        return name, path, args, kwargs

    def validate(self, value: object, model_instance: models.Model | None) -> None:
        super().validate(value, model_instance)
        if value is None:
            return
        from sandcorp_kit.storage.models import StoredFile

        stored = StoredFile.objects.filter(pk=value).first()
        if stored is None or not _fits(stored, self.purpose):
            raise ValidationError("ready 상태의 같은 purpose 파일만", code="invalid_file")


def _fits(stored: object, purpose: str) -> bool:
    from sandcorp_kit.storage.models import StoredFile

    return (
        isinstance(stored, StoredFile)
        and stored.status == StoredFile.Status.READY
        and stored.purpose == purpose
    )


def attach(principal: Principal, file_id: str, purpose: str) -> StoredFile:
    """주체가 읽을 수 있는 ready 파일 — 앱이 `KitFileField` 에 넣기 전에 부른다."""
    from sandcorp_kit.storage.errors import UploadRejected
    from sandcorp_kit.storage.service import get_file

    stored = get_file(principal, file_id)
    if not _fits(stored, purpose):
        raise UploadRejected("ready 상태의 같은 purpose 파일만", fields={"file": ["invalid_file"]})
    return stored
