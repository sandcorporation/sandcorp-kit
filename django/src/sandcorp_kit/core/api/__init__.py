"""키트 HTTP 층의 django-ninja 바탕(`ninja` extra). http 모듈만 import 한다.

앱은 `install(api)` 한 번과 `api.add_router("kit/<모듈>/", <모듈>.http.router(...))` 로 붙인다.
규약은 spec/modules/core.md 「HTTP(django-ninja)」.
"""

from sandcorp_kit.core.api.inputs import (
    JsonBody,
    KnownQuery,
    field_error,
    object_body,
    reject_unknown_query,
)
from sandcorp_kit.core.api.install import install
from sandcorp_kit.core.api.pathview import kit_router, seal
from sandcorp_kit.core.api.schemas import (
    REQUEST_ID_HEADER,
    TENANT_HEADER,
    KitCoreError,
    KitErrorBody,
    KitIn,
    KitOut,
    PrincipalOf,
    errors,
    headers,
    list_page,
)

__all__ = [
    "REQUEST_ID_HEADER",
    "TENANT_HEADER",
    "JsonBody",
    "KitCoreError",
    "KitErrorBody",
    "KitIn",
    "KitOut",
    "KnownQuery",
    "PrincipalOf",
    "errors",
    "field_error",
    "headers",
    "install",
    "kit_router",
    "list_page",
    "object_body",
    "reject_unknown_query",
    "seal",
]
