"""프롬프트 판(spec/modules/ai.md 「PromptVersion」).

코드는 기본 판을 `default_prompt(key, …)` 로 등록한다(앱의 `prompts.py`). 키의 판이 DB 에 하나도
없으면 첫 실행 때 기본으로 1판을 만든다. 고칠 때는 `publish` 가 새 판을 더하고 그 판만 `active`.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field

from django.db import IntegrityError, transaction
from django.db.models import Max

from sandcorp_kit.ai.models import PromptVersion
from sandcorp_kit.ai.providers import JSON
from sandcorp_kit.core.errors import NeedsHuman, Rejected

_VAR = re.compile(r"\{\{\s*([A-Za-z_][A-Za-z0-9_.]*)\s*\}\}")


class PromptMissing(NeedsHuman):
    code = "prompt_missing"
    status = 500


class PromptVariableMissing(Rejected):
    code = "prompt_variable_missing"
    status = 400


@dataclass(frozen=True, slots=True)
class DefaultPrompt:
    key: str
    template: str
    system: str = ""
    params: dict[str, JSON] = field(default_factory=dict)
    output_schema: dict[str, JSON] | None = None


_defaults: dict[str, DefaultPrompt] = {}


def default_prompt(
    key: str,
    *,
    template: str,
    system: str = "",
    params: dict[str, JSON] | None = None,
    output_schema: dict[str, JSON] | None = None,
) -> DefaultPrompt:
    prompt = DefaultPrompt(key, template, system, dict(params or {}), output_schema)
    _defaults[key] = prompt
    return prompt


def render(template: str, variables: Mapping[str, object]) -> str:
    """`{{ 이름 }}` 을 값으로 바꾼다. 값 속의 `{{ }}` 는 다시 해석하지 않는다."""
    missing = [name for name in _VAR.findall(template) if name not in variables]
    if missing:
        raise PromptVariableMissing(
            "프롬프트 변수가 없다", fields={name: ["required"] for name in missing}
        )
    return _VAR.sub(lambda m: str(variables[m.group(1)]), template)


def _active(key: str) -> PromptVersion | None:
    return PromptVersion.objects.filter(key=key, active=True).order_by("-version").first()


def active(key: str) -> PromptVersion:
    found = _active(key)
    if found is not None:
        return found
    base = _defaults.get(key)
    if base is not None and not PromptVersion.objects.filter(key=key).exists():
        try:
            with transaction.atomic():
                return PromptVersion.objects.create(
                    key=key,
                    version=1,
                    system=base.system,
                    template=base.template,
                    params=base.params,
                    output_schema=base.output_schema,
                    active=True,
                    created_by="default",
                )
        except IntegrityError:
            pass  # 동시에 다른 실행이 1판을 만들었다 — 아래에서 다시 찾는다
    # 첫 조회와 지금 사이에 다른 실행이 판을 만들었을 수 있다.
    found = _active(key)
    if found is None:
        raise PromptMissing(f"활성 판이 없다: {key}")
    return found


def publish(
    key: str,
    *,
    template: str,
    system: str = "",
    params: Mapping[str, JSON] | None = None,
    output_schema: dict[str, JSON] | None = None,
    created_by: str = "",
) -> PromptVersion:
    """새 판을 더하고 그 판만 활성으로. 앞 판은 그대로 남는다(앞 실행이 가리킨다)."""
    with transaction.atomic():
        list(PromptVersion.objects.select_for_update().filter(key=key))
        last = PromptVersion.objects.filter(key=key).aggregate(v=Max("version"))["v"] or 0
        PromptVersion.objects.filter(key=key, active=True).update(active=False)
        return PromptVersion.objects.create(
            key=key,
            version=last + 1,
            system=system,
            template=template,
            params=dict(params or {}),
            output_schema=output_schema,
            active=True,
            created_by=created_by,
        )
