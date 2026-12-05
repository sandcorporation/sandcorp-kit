"""필드 공개 규칙(spec/modules/core.md 「필드 공개」).

규칙은 모델 필드에 붙는다. `ListSpec`·(뒤 티켓의) `ModelToolset`·`SheetSpec`·감사 직렬화가
같은 규칙을 읽는다.

```python
class Student(TenantScoped):
    phone = models.CharField(max_length=20)
    access_code_hash = models.CharField(max_length=128)

    kit_fields: ClassVar[FieldRules] = {
        "phone": FieldRule(read_scope="student.read_contact"),
        "access_code_hash": FieldRule(secret=True),
    }
```
"""

import inspect
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol

from django.core.exceptions import FieldDoesNotExist
from django.db import models

from sandcorp_kit.core.scopes import has_scope

if TYPE_CHECKING:
    from sandcorp_kit.core.principal import Principal

KIT_FIELDS_ATTR = "kit_fields"
# 개인정보 표시 종류(M13). 마스킹 규칙은 privacy 앱이 가진다.
# `text` 는 자유 서술(문의 본문 등) — 통째로 가린다(길이도 드러내지 않는다).
PII_KINDS: tuple[str, ...] = (
    "name",
    "phone",
    "email",
    "address",
    "birth",
    "account",
    "rrn",
    "text",
)


@dataclass(frozen=True, slots=True)
class FieldRule:
    # 이 스코프가 없는 주체에게 필드를 내보내지 않고 검색·필터·정렬·집계에도 쓰지 않는다.
    read_scope: str | None = None
    # 누구에게도 내보내지 않는다. 목록 정의에 넣으면 정의 오류다.
    secret: bool = False
    # 개인정보 종류(`PII_KINDS`). privacy 앱이 켜져 있으면 출력·감사·로그·AI 입력에서 마스킹한다.
    pii: str | None = None
    # 주민등록번호(`rrn`)를 저장할 수 있는 법령 근거(법령명·조문). 없으면 시스템 점검 오류.
    legal_basis: str | None = None
    # 이 필드의 단건 원문 열람은 전역 `REQUIRE_REVEAL_REASON` 과 무관하게 사유가 필수다.
    reveal_reason: bool = False

    def __post_init__(self) -> None:
        if self.secret and self.read_scope:
            raise ValueError("secret 필드에는 read_scope 를 두지 않는다(누구도 읽지 못한다)")
        if self.pii is not None and self.pii not in PII_KINDS:
            raise ValueError(f"모르는 pii 종류 {self.pii!r} — {', '.join(PII_KINDS)}")
        if self.legal_basis is not None and self.pii != "rrn":
            raise ValueError('legal_basis 는 pii="rrn" 에만 둔다')


FieldRules = Mapping[str, FieldRule]

_OPEN = FieldRule()


def field_rule(model: type[models.Model], name: str) -> FieldRule:
    rules: FieldRules = getattr(model, KIT_FIELDS_ATTR, {})
    return rules.get(name, _OPEN)


def is_secret(model: type[models.Model], name: str) -> bool:
    return field_rule(model, name).secret


def can_read(model: type[models.Model], name: str, scopes: Iterable[str]) -> bool:
    """`scopes` 를 가진 주체가 `model.name` 을 읽을 수 있나. `secret` 은 언제나 아니다."""
    rule = field_rule(model, name)
    if rule.secret:
        return False
    return rule.read_scope is None or has_scope(scopes, rule.read_scope)


def pii_kind(model: type[models.Model], name: str) -> str | None:
    """`model.name` 의 개인정보 종류. `kit_fields` 의 `pii` 가 먼저, 없으면 필드의 `pii` 속성
    (`PhoneNumberField`). 표시가 없으면 None."""
    kind = field_rule(model, name).pii
    if kind is not None:
        return kind
    try:
        field = model._meta.get_field(name)
    except FieldDoesNotExist:
        return None
    found = getattr(field, "pii", None)
    return found if found in PII_KINDS else None


class PiiPolicy(Protocol):
    """privacy 앱이 설치하는 개인정보 정책. 앱이 없으면 설치되지 않고 표시는 아무 일도 안 한다."""

    def mask(self, kind: str, value: object) -> object: ...

    def scrub_input(self, value: object) -> object:
        """AI 입력 변수 — 개인정보(표시된 키·번호·메일·주민번호 꼴)를 마스킹한 사본."""
        ...

    def is_masked(self, value: object) -> bool:
        """마스킹한 값을 되올린 것으로 보이나 — 가져오기가 그런 칸을 거부한다."""
        ...

    def on_read(
        self,
        principal: "Principal",
        model: type[models.Model],
        fields: Sequence[str],
        count: int,
        *,
        target_id: object = "",
    ) -> None:
        """개인정보 필드가 든 목록·상세를 읽었다 — 접속기록(조회). 상세는 `target_id` 를 싣는다."""
        ...

    def on_export(
        self,
        principal: "Principal",
        model: type[models.Model],
        *,
        count: int,
        fields: Sequence[str],
        reveal: bool,
        reason: str | None,
        action: str,
    ) -> None:
        """개인정보 열이 든 내보내기·다운로드·가져오기 — 사유·원문 요청 확인과 접속기록.
        `reason=None` 은 사유를 묻지 않는 길(마스킹된 오류 파일·가져오기). 막히면 오류를 올린다
        (아무 것도 나가기 전에)."""
        ...

    def check_held(self, principal: "Principal", instance: models.Model) -> None:
        """법정 보관 중인 행(정보주체는 파기됐고 기록만 남은 것)을 일반 조회 입구가 읽는다 —
        `privacy.reveal` 이 없으면 막고, 읽으면 접속기록. 보관 중이 아니면 아무 일도 없다."""
        ...


_policy: PiiPolicy | None = None
_takes_target_id = False


def _accepts_target_id(function: object) -> bool:
    """`on_read` 가 키워드 `target_id`(또는 `**kwargs`)로 받나 — 옛 서명·위치 전용은 아니다."""
    try:
        parameters = inspect.signature(function).parameters  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return False
    keyword = (inspect.Parameter.POSITIONAL_OR_KEYWORD, inspect.Parameter.KEYWORD_ONLY)
    named = parameters.get("target_id")
    return (named is not None and named.kind in keyword) or any(
        p.kind is inspect.Parameter.VAR_KEYWORD for p in parameters.values()
    )


def install_pii_policy(policy: PiiPolicy | None) -> None:
    global _policy, _takes_target_id
    _policy = policy
    _takes_target_id = policy is not None and _accepts_target_id(policy.on_read)  # 등록 때 한 번


def call_on_read(
    policy: PiiPolicy,
    principal: "Principal",
    model: type[models.Model],
    fields: Sequence[str],
    count: int,
    target_id: object = "",
) -> None:
    """`policy.on_read` 를 부른다 — `target_id` 를 받는 정책에만 넘긴다(옛 서명은 그대로 돈다)."""
    if _takes_target_id:
        policy.on_read(principal, model, fields, count, target_id=target_id)
    else:
        policy.on_read(principal, model, fields, count)


def pii_policy() -> PiiPolicy | None:
    return _policy


def masked_value(model: type[models.Model], name: str, value: object) -> object:
    """`model.name` 값을 목록·상세와 같은 개인정보 마스킹을 거쳐 돌려준다. 개인정보 필드가 아니거나
    정책이 없으면 그대로 — 이력·요약처럼 목록 밖에서 같은 값을 보일 때 쓴다."""
    kind, policy = pii_kind(model, name), pii_policy()
    return policy.mask(kind, value) if kind is not None and policy is not None else value
