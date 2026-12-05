"""운영 점검 — 입구: `core.deploy.findings`·`template_findings` 와 관리 명령 `kit_check --deploy`.

문의함 설정이 어긋나면 오류(종료 1), 프록시 신뢰가 비면 경고(종료 코드 그대로).
"""

from __future__ import annotations

import io
from typing import Any

import pytest
from django.conf import LazySettings
from django.core.management import call_command
from django.core.management.base import CommandError

from sandcorp_kit.core import deploy
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.notify.models import Template
from tests.inquiry.conftest import QUIET, REPLY_TEMPLATE
from tests.inquiry_helpers import Sites, inquiry_settings


def _names(*, warning: bool) -> list[str]:
    return sorted(f.name for f in deploy.findings() if f.warning is warning)


def _apply(settings: LazySettings, *, proxies: object = ("10.0.0.0/8",), **section: Any) -> None:
    kit = inquiry_settings(**section)
    kit["AUDIT"] = {**kit.get("AUDIT", {}), "TRUSTED_PROXIES": proxies}
    settings.SANDCORP_KIT = kit


def test_a_correct_setup_has_no_inquiry_finding(settings: LazySettings) -> None:
    _apply(settings, limit={"WINDOW": 900, "MAX": 5}, KINDS=["general", "payment"])
    assert [n for n in _names(warning=False) if n.startswith("inquiry")] == []
    assert [n for n in _names(warning=True) if n.startswith("inquiry")] == []


def test_allow_atomic_is_an_error_in_production(settings: LazySettings) -> None:
    _apply(settings, limit=QUIET)  # 시험 설정이 켜 둔 값
    assert "inquiry_allow_atomic" in _names(warning=False)
    _apply(settings, limit={"MAX": 5})
    assert "inquiry_allow_atomic" not in _names(warning=False)


@pytest.mark.parametrize(
    ("name", "section"),
    [
        ("inquiry_limit", {"limit": {"WINDOW": 0}}),
        ("inquiry_limit", {"limit": {"MAX": -1}}),
        ("inquiry_limit", {"limit": {"MAX": True}}),
        ("inquiry_kinds", {"KINDS": []}),
        ("inquiry_kinds", {"KINDS": ["a", "a"]}),
        ("inquiry_kinds", {"KINDS": ["a", ""]}),
        ("inquiry_kinds", {"KINDS": "general"}),
        ("inquiry_notify", {"NOTIFY": {"TEMPLATE": "t"}}),
        ("inquiry_notify", {"NOTIFY": {"TO": ["a@x.test"]}}),
    ],
)
def test_each_wrong_value_is_an_error(
    settings: LazySettings, name: str, section: dict[str, Any]
) -> None:
    _apply(settings, **section)
    assert name in _names(warning=False)


def test_empty_trusted_proxies_is_only_a_warning(settings: LazySettings) -> None:
    _apply(settings, proxies=[], limit={"MAX": 5})
    assert "inquiry_trusted_proxies" in _names(warning=True)
    assert "inquiry_trusted_proxies" not in _names(warning=False)
    message = next(f.message for f in deploy.findings() if f.name == "inquiry_trusted_proxies")
    assert "모든 방문자가 한 IP 로 셈된다" in message
    _apply(settings, proxies=["10.0.0.0/8"], limit={"MAX": 5})
    assert "inquiry_trusted_proxies" not in _names(warning=True)


def test_missing_template_is_an_error_per_tenant(settings: LazySettings, sites: Sites) -> None:
    _apply(settings, limit={"MAX": 5}, REPLY_TEMPLATE=REPLY_TEMPLATE)
    found = deploy.template_findings()
    assert sorted(f.message.split()[-3] for f in found) == ["dasom", "hanbit"]
    assert {f.name for f in found} == {"inquiry_template"}
    with with_tenant(sites.hanbit):
        Template(key=REPLY_TEMPLATE, channel="email", subject="s", body="#{body}").save()
    assert [f.message.split()[-3] for f in deploy.template_findings()] == ["dasom"]


def test_no_template_setting_means_no_template_finding(
    settings: LazySettings, sites: Sites
) -> None:
    _apply(settings, limit={"MAX": 5})
    assert deploy.template_findings() == []


def test_kit_check_deploy_writes_the_lines(settings: LazySettings, sites: Sites) -> None:
    _apply(settings, proxies=[], limit=QUIET, REPLY_TEMPLATE=REPLY_TEMPLATE)
    err = io.StringIO()
    with pytest.raises(CommandError):
        call_command("kit_check", "--deploy", stderr=err, stdout=io.StringIO())
    text = err.getvalue()
    assert "배포 inquiry_allow_atomic" in text
    assert "배포 inquiry_template" in text
    assert "경고: 배포 inquiry_trusted_proxies" in text
