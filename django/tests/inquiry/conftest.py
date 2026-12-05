"""문의함 시험 픽스처 — 테넌트 둘."""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from django.conf import LazySettings

from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.models import Tenant
from tests.inquiry_helpers import Sites, inquiry_settings


@pytest.fixture
def sites(db: None) -> Sites:
    """테넌트 둘(문맥은 열지 않는다 — HTTP 시험은 요청이 문맥을 정한다)."""
    hanbit = Tenant.objects.create(slug="hanbit", name="한빛")
    return Sites(hanbit, Tenant.objects.create(slug="dasom", name="다솜"))


@pytest.fixture
def in_hanbit(sites: Sites) -> Iterator[Sites]:
    """서비스 시험 — 한빛 문맥 안."""
    with with_tenant(sites.hanbit):
        yield sites


# 여러 번 접수하는 시험이 한도에 걸리지 않게 크게 둔다(한도 시험은 `inquiry_settings(limit=…)`).
QUIET: dict[str, object] = {"ALLOW_ATOMIC": True, "MAX": 10_000}


@pytest.fixture(autouse=True)
def _allow_atomic(settings: LazySettings) -> None:
    """시험은 TestCase 의 바깥 `atomic` 안에서 돈다 — 시험 설정에서만 접수 한도 거부를 푼다.
    감지·롤백 시험(`transaction=True`)은 `strict_atomic` 으로 되돌려 돈다."""
    settings.SANDCORP_KIT = inquiry_settings(limit=QUIET)
