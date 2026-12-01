"""오류 규칙의 HTTP·CLI 입구(spec/modules/core.md 「오류 계약표」 — 입구).

설정 오류 정제 벡터 `core/config-errors.json` 과, 키트 뷰·CLI 입구의 성공·거부. 미들웨어 자체
거부·자원 서버·웹훅·`readyz`·줄 오류의 거부는 `core/compat/errors/direct.json`·`sheets-row.json`
(호환 벡터)이 맡는다.
"""

from __future__ import annotations

import importlib
import logging
from collections.abc import Iterator

import pytest
from django.core.management import CommandError, call_command, get_commands, load_command_class
from django.http import Http404, HttpRequest, HttpResponse
from django.test import Client
from django.urls import path

from sandcorp_kit.core.commands import KitCommand
from sandcorp_kit.core.errors import Conflict, KitConfigError
from sandcorp_kit.core.signals import kit_ops_alert
from tests.vectors import Case, cases, load

CONFIG = load("core/config-errors.json")
_RAISE: dict[str, BaseException] = {}


def _build(spec: Case) -> BaseException:
    module, _, name = spec["class"].rpartition(".")
    found = getattr(importlib.import_module(module), name)
    error = found(*spec["args"])
    assert isinstance(error, BaseException)
    return error


def _raising(request: HttpRequest) -> HttpResponse:
    raise _RAISE["error"]


def _ok(request: HttpRequest) -> HttpResponse:
    return HttpResponse("ok")


def _customer_404(request: HttpRequest) -> HttpResponse:
    raise Http404("고객 뷰")


urlpatterns = [
    path("raise", _raising),
    path("ok", _ok),
    path("customer-404", _customer_404),
]


class _Command(KitCommand):
    def handle(self, *args: object, **options: object) -> None:
        if "error" in _RAISE:
            raise _RAISE["error"]
        self.stdout.write("done")


@pytest.fixture
def alerts() -> Iterator[list[str]]:
    seen: list[str] = []

    def receiver(sender: object, boundary: str, **_: object) -> None:
        seen.append(boundary)

    kit_ops_alert.connect(receiver, weak=False)
    yield seen
    kit_ops_alert.disconnect(receiver)
    _RAISE.clear()


def _logged(caplog: pytest.LogCaptureFixture, error: BaseException) -> bool:
    return any(
        type(error).__name__ in r.getMessage() and str(error) in r.getMessage()
        for r in caplog.records
        if r.name == "sandcorp_kit.ops"
    )


@pytest.mark.django_db
@pytest.mark.urls(__name__)
@pytest.mark.parametrize("case", cases(CONFIG, {"boundary", "raise"}))
def test_config_error_vector(
    case: Case, alerts: list[str], caplog: pytest.LogCaptureFixture
) -> None:
    error = _RAISE["error"] = _build(case["raise"])
    caplog.set_level(logging.ERROR, logger="sandcorp_kit.ops")
    seen: dict[str, object]
    if case["boundary"] == "http":
        response = Client().get("/raise")
        seen = {"status": response.status_code, "body": response.json()}
        # 응답에는 클래스 이름도 원래 메시지도 없다.
        assert type(error).__name__ not in response.content.decode()
        assert str(error) not in response.content.decode() or case["expect"]["status"] < 500
    else:
        assert case["boundary"] == "cli"
        with pytest.raises(CommandError) as raised:
            call_command(_Command())
        seen = {"returncode": raised.value.returncode, "message": str(raised.value)}
    seen |= {"alerts": alerts, "logged": _logged(caplog, error)}
    assert seen == case["expect"]


# --- 성공 길: 같은 입구가 오류 없이 지나간다 ---


@pytest.mark.django_db
@pytest.mark.urls(__name__)
def test_kit_view_success_passes_through(alerts: list[str]) -> None:
    response = Client().get("/ok")
    assert (response.status_code, response.content, alerts) == (200, b"ok", [])


@pytest.mark.django_db
@pytest.mark.urls(__name__)
def test_customer_django_404_is_left_to_django(alerts: list[str]) -> None:
    response = Client().get("/customer-404")
    assert response.status_code == 404
    assert response.get("Content-Type", "").startswith("text/html")
    assert alerts == []


def test_cli_success_passes_through(alerts: list[str]) -> None:
    out = call_command(_Command())
    assert out == "done\n" or out is None
    assert alerts == []


def test_cli_command_error_passes_unchanged(alerts: list[str]) -> None:
    _RAISE["error"] = CommandError("명령이 직접 올린 오류", returncode=3)
    with pytest.raises(CommandError) as raised:
        call_command(_Command())
    assert (raised.value.returncode, str(raised.value), alerts) == (3, "명령이 직접 올린 오류", [])


@pytest.mark.parametrize(
    "command",
    ["kit_audit_verify", "kit_clients", "kit_keys", "kit_worker", "kit_jobs", "kit_mcp_tools"],
)
def test_every_kit_command_is_on_the_cli_boundary(command: str) -> None:
    found = load_command_class(get_commands()[command], command)
    assert isinstance(found, KitCommand)


def test_config_error_in_kit_command_is_exit_1(alerts: list[str]) -> None:
    _RAISE["error"] = KitConfigError("UNKNOWN 어댑터")
    with pytest.raises(CommandError) as raised:
        call_command(_Command())
    assert raised.value.returncode == 1
    assert alerts == ["cli"]


def test_conflict_in_kit_command_is_exit_1(alerts: list[str]) -> None:
    _RAISE["error"] = Conflict("이미 했다")
    with pytest.raises(CommandError) as raised:
        call_command(_Command())
    assert (raised.value.returncode, alerts) == (1, [])
