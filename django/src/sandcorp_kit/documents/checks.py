"""설정 점검 — 문서 PDF 는 파일 저장소(storage)와 감사(audit)가 깔려 있어야 하고,
렌더러(WeasyPrint)는 `[documents]` extra 로 들어온다.
렌더러가 없으면 발행이 `unavailable` 로 실패하므로 미리 알린다."""

import importlib.util
from collections.abc import Mapping, Sequence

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
    found.extend(_signing_checks())
    return found


def _signing_checks() -> list[checks.CheckMessage]:
    """전자서명에 필요한 것 — 서명을 받지 않는 앱도 있어 모두 경고다(서명 요청이 실패로 알린다)."""
    from sandcorp_kit.core.conf import kit_settings

    found: list[checks.CheckMessage] = []
    if not apps.is_installed("sandcorp_kit.notify"):
        found.append(
            checks.Warning(
                "notify 앱이 없다 — 서명 링크·코드를 보낼 수 없어 서명 요청이 실패한다",
                hint="INSTALLED_APPS 에 'sandcorp_kit.notify' 를 넣는다",
                id="kit_documents.W002",
            )
        )
    conf = kit_settings().get("DOCUMENTS", {})
    base = conf.get("SIGN_BASE_URL", "") if isinstance(conf, Mapping) else ""
    if not (isinstance(base, str) and base.startswith("https://") and not base.endswith("/")):
        found.append(
            checks.Warning(
                "DOCUMENTS.SIGN_BASE_URL 이 없거나 https:// 로 시작하지 않는다 — 서명자가 받은 "
                "링크를 열 수 없다",
                hint='SANDCORP_KIT["DOCUMENTS"]["SIGN_BASE_URL"] = "https://<서명 화면 주소>"',
                id="kit_documents.W003",
            )
        )
    audit = kit_settings().get("AUDIT", {})
    if not (isinstance(audit, Mapping) and audit.get("HASH_CHAIN")):
        found.append(
            checks.Warning(
                "AUDIT.HASH_CHAIN 이 꺼져 있다 — 전자서명 요청이 거부된다(증적을 사슬에 남긴다)",
                hint='SANDCORP_KIT["AUDIT"]["HASH_CHAIN"] = True',
                id="kit_documents.W004",
            )
        )
    if importlib.util.find_spec("pypdf") is None:
        found.append(
            checks.Warning(
                "pypdf 가 없다 — 서명 완료본(원본 + 서명 쪽)을 합칠 수 없다",
                hint="pip install 'sandcorp-kit[documents]'",
                id="kit_documents.W005",
            )
        )
    return found
