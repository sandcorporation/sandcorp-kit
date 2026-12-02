"""설정 점검 — 문서 PDF 는 파일 저장소(storage)와 감사(audit)가 깔려 있어야 하고,
렌더러(WeasyPrint)는 `[documents]` extra 로 들어온다.
렌더러가 없으면 발행이 `unavailable` 로 실패하므로 미리 알린다."""

import importlib.util
from collections.abc import Sequence

from django.apps import AppConfig, apps
from django.core import checks


@checks.register(checks.Tags.compatibility)
def check_documents(
    app_configs: Sequence[AppConfig] | None = None, **kwargs: object
) -> list[checks.CheckMessage]:
    found: list[checks.CheckMessage] = []
    for name in ("sandcorp_kit.storage", "sandcorp_kit.audit"):
        if not apps.is_installed(name):
            found.append(
                checks.Error(
                    f"kit_documents 는 {name} 앱이 필요하다",
                    hint=f"INSTALLED_APPS 에 {name!r} 를 넣는다",
                    id="kit_documents.E001",
                )
            )
    if importlib.util.find_spec("weasyprint") is None:
        found.append(
            checks.Warning(
                "문서 PDF 렌더러(WeasyPrint)가 없다 — 발행이 render_failed(unavailable)로 끝난다",
                hint="pip install 'sandcorp-kit[documents]' (시스템에 pango 가 필요하다)",
                id="kit_documents.W001",
            )
        )
    return found
