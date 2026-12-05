"""문의함 시험 픽스처 — 테넌트 둘."""

from __future__ import annotations

from collections.abc import Iterator

import pytest

from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.models import Tenant
from tests.inquiry_helpers import Sites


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
