"""키트 Schema 바탕과 OpenAPI 선언 조각.

Schema 이름은 앱 문서의 components 에서 앱 것과 겹치지 않게 `Kit` 으로 시작한다(ninja 는 이름이
같으면 하나를 덮어쓴다).
"""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

from django.db import models
from django.http import HttpRequest
from ninja import Schema
from pydantic import ConfigDict

from sandcorp_kit.core.listing import ListSpec, list_response
from sandcorp_kit.core.principal import Principal

PrincipalOf = Callable[[HttpRequest], Principal]


class KitIn(Schema):
    """JSON **본문** Schema 의 바탕 — 문자열 `"1"` 을 수로 받지 않는다.

    질의·경로·머리·폼처럼 문자열로 오는 입력에는 쓰지 않는다. 모르는 키를 거부하는 곳은
    `model_config = ConfigDict(extra="forbid")` 를 더한다.
    """

    model_config = ConfigDict(strict=True)


class KitOut(Schema):
    """응답 Schema 의 바탕 — 서비스가 새 키를 내면 조용히 잘리지 않고 실패한다."""

    model_config = ConfigDict(extra="forbid")


class KitErrorBody(Schema):
    """core.yaml `Error`. 오류 응답은 `KitError` 가 만들고 이 Schema 는 문서에만 쓴다."""

    error: str
    message: str
    fields: dict[str, list[str]]


class KitCoreError(KitErrorBody):
    """core.yaml `Error` 전부 — `module` 은 `feature_unavailable`(501)에만 있다."""

    module: str | None = None


def list_page(
    spec: ListSpec,
    request: HttpRequest,
    principal: Principal,
    queryset: models.QuerySet[models.Model] | None = None,
) -> dict[str, Any]:
    """`list_response` 의 본문을 응답 Schema 에 넘길 dict 로 — 값 모양(시각 `…Z`·밀리초)이 같다."""
    body: dict[str, Any] = json.loads(list_response(spec, request, principal, queryset).content)
    return body


def errors(*statuses: int) -> dict[int, Any]:
    """`response={200: XxxOut, **errors(401, 403)}`."""
    return dict.fromkeys(statuses, KitErrorBody)


# 미들웨어가 읽는 머리 — 연산 인자가 아니라 문서에만 싣는다(spec/openapi 의 같은 이름 인자).
TENANT_HEADER = ("X-Tenant", "다중 테넌트에서 테넌트 slug(spec/modules/core.md 「요청 해석」)")
REQUEST_ID_HEADER = ("X-Request-ID", "`[A-Za-z0-9._-]{1,64}` 이면 감사 기록의 `request_id`")


def headers(*named: tuple[str, str]) -> dict[str, Any]:
    """`openapi_extra=headers(TENANT_HEADER, …)` — 선택 머리 인자를 문서에 더한다."""
    return {
        "parameters": [
            {
                "in": "header",
                "name": name,
                "required": False,
                "description": description,
                "schema": {"type": "string"},
            }
            for name, description in named
        ]
    }
