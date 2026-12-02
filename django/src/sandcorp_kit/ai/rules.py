"""자동화 규칙(spec/modules/ai.md 「자동화 규칙」) — 트리거 → 조건 → AiRun → 제안 → (auto 면) 실행.

    rule = rules.save_rule(owner, name="신규 예약 분류", trigger="booking.created",
                           condition=[{"field": "status", "op": "eq", "value": "requested"}],
                           purpose="classify.booking", action_key="booking.classify",
                           mode="auto", scopes=["booking.update"])
    rules.fire("booking.created", fields={"booking": 12, "status": "requested"})  # 업무 트랜잭션 안
    rules.process_due()                                                          # 워커 `ai.rules`

- `fire` 는 지금 트랜잭션에 `RuleRun`(pending)만 쌓는다 — LLM 호출은 커밋 뒤 워커가 한다. 업무가
  롤백되면 걸림도 사라지고, 커밋 직후 프로세스가 죽어도 다음 워커가 처리한다. 주기 트리거는
  `kit_jobs` 작업이 `fire(..., dedupe=run.idempotency_key)` 로 쏜다(같은 회차는 한 번만 쌓인다).
- 조건은 코드 없는 필드 비교 목록(모두 참). 연산자는 `operator` 로 더한다.
- 저장 때 규칙 스코프가 owner 의 스코프보다 넓으면 거부(`rule_scope_exceeds_owner`), 동작
  스코프를 규칙 스코프가 덮어야 한다. 권한을 넓히는 바꾸기(`set_rule` 의 auto 로 올리기·다시
  켜기)도 같은 검사를 바꾸는 사람과 owner 지금 역할에 건다.
- 제안 payload = 이벤트 필드 + AI JSON 출력(객체면) + 동작 `draft_field` ← AI 글.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable, Mapping, Sequence
from datetime import timedelta
from typing import TypedDict

from django.core.exceptions import ImproperlyConfigured
from django.db import IntegrityError, models, transaction
from django.db.models import Count, F, Q

from sandcorp_kit.ai import actions, queue, service
from sandcorp_kit.ai.models import LEASE_FIELD, AiRun, Proposal, Rule, RuleRun
from sandcorp_kit.ai.providers import JSON
from sandcorp_kit.ai.signals import rule_toggled
from sandcorp_kit.audit.record import JSONValue, record_change
from sandcorp_kit.audit.security import refuse
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.errors import (
    InvalidArgs,
    KitConfigError,
    KitError,
    NotFound,
    NotPermitted,
    config_failure,
)
from sandcorp_kit.core.events import emit
from sandcorp_kit.core.ext.registry import Registry, code_identity
from sandcorp_kit.core.ids import new_ulid
from sandcorp_kit.core.lease import expired as lease_expired
from sandcorp_kit.core.lease import held as lease_held
from sandcorp_kit.core.lease import take_over as lease_take_over
from sandcorp_kit.core.principal import SESSION_ISSUER, Principal
from sandcorp_kit.core.scoped import get_scoped, scoped_update
from sandcorp_kit.core.scopes import covers_all, has_scope, invalid_patterns, normalize
from sandcorp_kit.perm.check import require

log = logging.getLogger(__name__)

MANAGE_SCOPE = "ai.manage"
LEASE = timedelta(minutes=5)
MAX_ATTEMPTS = 3
WINDOW = timedelta(days=7)


class RuleScopeExceedsOwner(NotPermitted):
    code = "rule_scope_exceeds_owner"
    status = 403
    security = True


# ── 조건 ──────────────────────────────────────────────────────────────────

Operator = Callable[[JSON, JSON], bool]


def _ordered(name: str) -> Operator:
    """수끼리·글자끼리만 비교한다(섞이면 거짓)."""

    def run(left: JSON, right: JSON) -> bool:
        if isinstance(left, bool) or isinstance(right, bool):
            return False
        if isinstance(left, int | float) and isinstance(right, int | float):
            a: float | str = float(left)
            b: float | str = float(right)
        elif isinstance(left, str) and isinstance(right, str):
            a, b = left, right
        else:
            return False
        if name == "gt":
            return a > b  # type: ignore[operator]  # 같은 종류임을 위에서 확인했다
        if name == "gte":
            return a >= b  # type: ignore[operator]
        if name == "lt":
            return a < b  # type: ignore[operator]
        return a <= b  # type: ignore[operator]

    return run


def _in(left: JSON, right: JSON) -> bool:
    return isinstance(right, list) and left in right


def _contains(left: JSON, right: JSON) -> bool:
    if isinstance(left, str) and isinstance(right, str):
        return right in left
    return isinstance(left, list) and right in left


_DEFAULT_OPERATORS: dict[str, Operator] = {
    "eq": lambda left, right: left == right,
    "ne": lambda left, right: left != right,
    "gt": _ordered("gt"),
    "gte": _ordered("gte"),
    "lt": _ordered("lt"),
    "lte": _ordered("lte"),
    "in": _in,
    "contains": _contains,
    "exists": lambda left, right: (left is not None) == bool(right),
}


def _validate_operator(name: str, func: Operator) -> None:
    if not isinstance(name, str) or not name or not callable(func):
        raise ImproperlyConfigured(f"조건 연산자 선언이 틀렸다: {name!r}")


# 연산자 이름 → 함수. 기본 연산자는 `kit_ai` 앱 적재 때 등록한다(`register_defaults`).
OPERATORS: Registry[str, Operator] = Registry(
    "ai.operators", identity=code_identity, validate=_validate_operator
)


def operator(name: str) -> Callable[[Operator], Operator]:
    """조건 연산자를 더한다(확장 지점). 같은 이름을 다른 함수로 다시 걸면 `RegistryConflict`
    (`ValueError`)."""

    def register(func: Operator) -> Operator:
        return OPERATORS.register(name, func)

    return register


def register_defaults() -> None:
    for name, func in _DEFAULT_OPERATORS.items():
        OPERATORS.register(name, func)


def _clauses(condition: object) -> list[dict[str, JSON]]:
    """조건 모양 검사 — 틀리면 `InvalidArgs`."""
    if not isinstance(condition, list):
        raise InvalidArgs("조건은 목록이다", fields={"condition": ["invalid"]})
    clauses: list[dict[str, JSON]] = []
    for index, clause in enumerate(condition):
        where = f"condition[{index}]"
        if not isinstance(clause, dict) or set(clause) - {"field", "op", "value"}:
            raise InvalidArgs("조건 항목은 {field, op, value}", fields={where: ["invalid"]})
        field, name = clause.get("field"), clause.get("op")
        if not isinstance(field, str) or not field:
            raise InvalidArgs("조건 field 가 필요하다", fields={where: ["field"]})
        if not isinstance(name, str) or name not in OPERATORS:
            raise InvalidArgs("모르는 조건 연산자", fields={where: ["op"]})
        clauses.append({"field": field, "op": name, "value": clause.get("value")})
    return clauses


def matches(condition: Sequence[Mapping[str, JSON]], fields: Mapping[str, JSON]) -> bool:
    """모든 항목이 참인가(빈 조건은 참). 모르는 연산자는 거짓(저장 뒤 연산자가 사라진 경우)."""
    for clause in condition:
        name = clause.get("op")
        func = OPERATORS.get(name) if isinstance(name, str) else None
        field = clause.get("field")
        if func is None or not isinstance(field, str):
            return False
        if not func(fields.get(field), clause.get("value")):
            return False
    return True


# ── 저장·켜기/끄기 ───────────────────────────────────────────────────────


def save_rule(
    owner: Principal,
    *,
    name: str,
    trigger: str,
    purpose: str,
    action_key: str,
    scopes: Sequence[str],
    condition: object = (),
    mode: str = Rule.Mode.APPROVE,
    prompt_key: str = "",
    enabled: bool = True,
) -> Rule:
    """규칙을 만든다. owner = 부른 사람(`ai.manage`). 규칙 스코프는 owner 스코프 안이어야 한다."""
    if owner.user_id is None:
        raise refuse(
            queue.SessionRequired("사람 사용자만 규칙 owner 가 될 수 있다"),
            MANAGE_SCOPE,
            "requester",
        )
    require(owner, MANAGE_SCOPE)
    clauses = _clauses(list(condition) if isinstance(condition, tuple) else condition)
    if mode not in Rule.Mode.values:
        raise InvalidArgs("mode 는 auto·approve", fields={"mode": ["invalid"]})
    if mode == Rule.Mode.AUTO and not _web_session(owner):
        raise refuse(
            queue.SessionRequired("auto 규칙은 키트 웹 세션에서만 만든다"),
            MANAGE_SCOPE,
            "session_required",
        )
    if not trigger or not purpose or not name:
        raise InvalidArgs("이름·트리거·용도가 필요하다", fields={"trigger": ["required"]})
    try:
        act = actions.find(action_key)
    except actions.UnknownAction as error:
        raise InvalidArgs("모르는 동작", fields={"action_key": ["unknown"]}) from error
    if bad := invalid_patterns(scopes):
        raise InvalidArgs("틀린 스코프", fields={"scopes": bad})
    wanted = normalize(scopes)
    if not has_scope(wanted, act.scope):
        raise InvalidArgs(
            f"규칙 스코프가 동작 스코프 {act.scope} 를 덮지 않는다", fields={"scopes": ["action"]}
        )
    _within(owner.scopes, wanted)
    at = now()
    with transaction.atomic():
        rule = Rule(
            name=name,
            trigger=trigger,
            condition=clauses,
            purpose=purpose,
            prompt_key=prompt_key,
            action_key=act.key,
            mode=mode,
            scopes=sorted(wanted),
            enabled=enabled,
            owner=owner.user_id,
            created_at=at,
            updated_at=at,
        )
        rule.save()
        record_change(
            "rule.created",
            target_type="rule",
            target_id=rule.pk,
            changes={"enabled": (None, enabled), "mode": (None, mode)},
            meta={"trigger": trigger, "action_key": act.key, "scopes": sorted(wanted)},
        )
    return rule


def set_rule(
    principal: Principal,
    rule_id: int,
    *,
    enabled: bool | None = None,
    mode: str | None = None,
    version: int | None = None,
) -> Rule:
    """켜기/끄기·mode 바꾸기(`ai.manage`). 조건부 갱신 — 판이 다르면 409 `proposal_conflict`."""
    require(principal, MANAGE_SCOPE)
    if mode is not None and mode not in Rule.Mode.values:
        raise InvalidArgs("mode 는 auto·approve", fields={"mode": ["invalid"]})
    rule = load(rule_id)
    if mode == Rule.Mode.AUTO and mode != rule.mode and not _web_session(principal):
        # auto 는 사람 승인을 걷어낸다 — 결정과 같이 웹 세션에서만
        raise refuse(
            queue.SessionRequired("auto 로 바꾸기는 키트 웹 세션에서만 한다"),
            MANAGE_SCOPE,
            "session_required",
            target=rule,
        )
    raising = (mode == Rule.Mode.AUTO and rule.mode != Rule.Mode.AUTO) or (
        enabled is True and not rule.enabled
    )
    if raising:
        # 권한을 넓히는 바꾸기(auto 로 올리기·다시 켜기) — 꺼진 채 auto 로 올려 두는 것도 넓히기다.
        # 규칙 스코프가 바꾸는 사람과 owner 지금 역할 안이어야 한다. 끄기·approve 로 내리기는 그냥.
        _within(principal.scopes, rule.scopes, target=rule)
        owner = queue.rule_member(rule.owner)
        _within(owner.scopes if owner is not None else frozenset(), rule.scopes, target=rule)
    values: dict[str, object] = {}
    changes: dict[str, tuple[JSONValue, JSONValue]] = {}
    if enabled is not None and enabled != rule.enabled:
        values["enabled"] = enabled
        changes["enabled"] = (rule.enabled, enabled)
    if mode is not None and mode != rule.mode:
        values["mode"] = mode
        changes["mode"] = (rule.mode, mode)
    if not values:
        return rule
    with transaction.atomic():
        won = scoped_update(
            Rule.objects.filter(pk=rule.pk, version=rule.version if version is None else version),
            version=F("version") + 1,
            updated_at=now(),
            **values,
        )
        if won == 0:
            raise queue.ProposalConflict("규칙이 그새 바뀌었다")
        rule.refresh_from_db()
        record_change("rule.toggled", target_type="rule", target_id=rule.pk, changes=changes)
        by = principal.user_id or principal.sub
        emit(
            "ai.rule.toggled",
            payload={"rule": rule.pk, "by": by},
            aggregate=rule,
            actor=principal,
            signal=rule_toggled,
            sender=Rule,
            signal_kwargs={"rule": rule, "by": by},
        )
    return rule


def _within(held: Iterable[str], wanted: Iterable[str], *, target: Rule | None = None) -> None:
    """「규칙 스코프 ⊆ 주체 스코프」 — 규칙을 만들거나 권한을 넓히는 모든 입구가 부른다."""
    if not covers_all(held, normalize(wanted)):
        raise refuse(
            RuleScopeExceedsOwner("규칙 스코프가 owner·바꾸는 사람 스코프보다 넓다"),
            MANAGE_SCOPE,
            "rule_scope_exceeds_owner",
            target=target,
        )


def _web_session(principal: Principal) -> bool:
    return (
        principal.iss == SESSION_ISSUER and principal.via == "web" and principal.user_id is not None
    )


def load(rule_id: int) -> Rule:
    try:
        return get_scoped(Rule, rule_id)
    except Rule.DoesNotExist as error:
        raise NotFound("규칙이 없다") from error


# ── 트리거 ────────────────────────────────────────────────────────────────


def fire(event: str, *, fields: Mapping[str, JSON], dedupe: str | None = None) -> list[RuleRun]:
    """문맥 테넌트의 켜진 규칙 중 트리거가 `event` 이고 조건이 맞는 것마다 `RuleRun` 을 쌓는다.

    부른 쪽 트랜잭션 안에서 쓴다. `dedupe` 가 같은 걸림은 규칙마다 한 번(주기 회차·대상 키).
    """
    stored: dict[str, JSON] = dict(fields)
    created: list[RuleRun] = []
    depth = queue.chain_depth.get()
    too_deep = depth > queue.max_chain_depth()
    for rule in Rule.objects.filter(trigger=event, enabled=True).order_by("pk"):
        if not matches(rule.condition, stored):
            continue
        run = RuleRun(
            rule=rule, event=event, dedupe_key=dedupe or new_ulid(), fields=stored, depth=depth
        )
        if too_deep:  # 규칙 연쇄 상한 — 실행하지 않고 걸림만 skipped 로 남긴다
            log.warning("규칙 %s: 연쇄 깊이 %s 가 상한을 넘어 실행하지 않는다", rule.pk, depth)
            run.status = RuleRun.Status.SKIPPED
            run.failure = "chain_too_deep"
            run.finished_at = now()
        try:
            with transaction.atomic():
                run.save()
        except IntegrityError:
            continue  # 같은 회차·대상이 이미 쌓였다
        created.append(run)
    return created


# ── 처리(워커) ────────────────────────────────────────────────────────────


def _close(run: RuleRun, status: str, failure: str = "", **values: object) -> RuleRun:
    """끝 상태를 쓴다 — 내가 잡은 회차(`attempts`)이고 임대가 살아 있을 때만(E2 #81). 임대가
    끝났으면 아무도 다시 잡지 않았어도 쓰지 않는다 — 다시 잡은 쪽이 처음부터 한다."""
    mine = lease_held(Q(attempts=run.attempts), field=LEASE_FIELD)
    scoped_update(
        RuleRun.objects.filter(Q(pk=run.pk, status=RuleRun.Status.RUNNING) & mine),
        status=status,
        failure=failure,
        lease_until=None,
        finished_at=now(),
        **values,
    )
    run.refresh_from_db()
    return run


class _Lost(Exception):
    pass


def _claim(run_id: str) -> RuleRun | None:
    at = now()
    until = at + LEASE
    claimed = scoped_update(
        RuleRun.objects.filter(pk=run_id, status=RuleRun.Status.PENDING),
        status=RuleRun.Status.RUNNING,
        lease_until=until,
        attempts=F("attempts") + 1,
    )
    if claimed == 0:
        claimed = lease_take_over(
            RuleRun.objects,
            run_id,
            RuleRun.Status.RUNNING,
            at=at,
            until=until,
            field=LEASE_FIELD,
        )
    if claimed == 0:
        return None
    return get_scoped(RuleRun, run_id)


def _executor(rule: Rule, origin: Principal) -> Principal:
    return Principal(
        iss=queue.EXECUTOR_ISSUER,
        sub=f"rule:{rule.pk}",
        kind="ai",
        via="ai",
        tenant_id=origin.tenant_id,
        membership_id=origin.membership_id,
        scopes=origin.scopes,
        display=f"ai:rule:{rule.pk}",
    )


def _payload(
    act: actions.Action, fields: Mapping[str, JSON], record: AiRun
) -> tuple[dict[str, JSON], str]:
    output = record.output if isinstance(record.output, dict) else {}
    text = output.get("text")
    text = text if isinstance(text, str) else ""
    payload: dict[str, JSON] = dict(fields)
    data = output.get("json")
    if isinstance(data, dict):
        payload.update(data)
    if act.draft_field is not None and not isinstance(payload.get(act.draft_field), str):
        payload[act.draft_field] = text
    return payload, text


def process(run_id: str) -> RuleRun | None:
    """걸림 하나를 처리한다. 다른 워커가 잡고 있으면 None."""
    run = _claim(run_id)
    if run is None:
        return None
    rule = run.rule
    if run.attempts > MAX_ATTEMPTS:
        return _close(run, RuleRun.Status.FAILED, "attempts_exhausted")
    if not rule.enabled:
        return _close(run, RuleRun.Status.SKIPPED, "rule_disabled")
    origin = queue.rule_origin(rule)
    if origin is None:
        return _close(run, RuleRun.Status.FAILED, "origin_inactive")
    try:
        act = actions.find(rule.action_key)
    except actions.UnknownAction:
        return _close(run, RuleRun.Status.FAILED, "unknown_action")
    try:
        record = service.run(
            _executor(rule, origin),
            rule.purpose,
            variables=run.fields,
            input_ref=f"rule:{rule.pk}:{run.pk}",
            prompt_key=rule.prompt_key or None,
        )
    except KitError as error:  # 프롬프트 변수 없음 등 — 다시 돌아도 같다
        return _close(run, RuleRun.Status.FAILED, error.code)
    except KitConfigError as error:  # 제공자 바인딩(DEMO_MODE·fake 허용·계정) — 고칠 사람은 배포자
        config_failure("worker ai.rules", error)
        return _close(run, RuleRun.Status.FAILED, "misconfigured")
    if record.status != AiRun.Status.OK:
        return _close(run, RuleRun.Status.FAILED, f"ai_{record.status}", ai_run=record)
    payload, text = _payload(act, run.fields, record)
    try:
        with transaction.atomic():
            proposal = queue.propose_rule(
                rule,
                origin,
                payload=payload,
                draft_text=text if act.draft_field is not None else None,
                reason=f"규칙 「{rule.name}」",
                ai_run=record,
            )
            closed = _close(run, RuleRun.Status.DONE, ai_run=record, proposal=proposal)
            if closed.proposal_id != proposal.pk:
                raise _Lost  # 임대가 끝나 다른 워커가 잡았다 — 이 제안은 되돌린다
    except _Lost:
        return None
    except KitError as error:
        return _close(run, RuleRun.Status.FAILED, error.code, ai_run=record)
    if proposal.status == Proposal.Status.APPROVED:  # auto — 커밋 뒤 바로 실행
        queue.execute(proposal.pk)
    return run


def process_due(limit: int = 50) -> dict[str, int]:
    """워커 몫(문맥 테넌트): 쌓인 걸림과 임대가 끝난 걸림을 처리한다."""
    due = RuleRun.objects.filter(
        Q(status=RuleRun.Status.PENDING)
        | lease_expired(RuleRun.Status.RUNNING, now(), field=LEASE_FIELD)
    ).order_by("created_at", "pk")
    done = 0
    for pk in list(due.values_list("pk", flat=True)[:limit]):
        try:
            if process(pk) is not None:
                done += 1
        except Exception:  # 하나가 터져도 나머지는 — 임대가 끝나면 다시 잡힌다
            log.exception("규칙 걸림 %s 처리 실패", pk)
    return {"processed": done}


# ── 집계 ──────────────────────────────────────────────────────────────────


class Stats(TypedDict):
    runs_7d: int
    auto_7d: int
    pending: int
    failed_7d: int


def with_stats(rules: models.QuerySet[Rule]) -> list[tuple[Rule, Stats]]:
    since = now() - WINDOW
    runs: dict[int, tuple[int, int]] = {
        row["rule"]: (row["total"], row["failed"])
        for row in RuleRun.objects.filter(rule__in=rules, created_at__gte=since)
        .values("rule")
        .annotate(
            total=Count("pk"),
            failed=Count("pk", filter=Q(status=RuleRun.Status.FAILED)),
        )
    }
    proposals: dict[int, tuple[int, int, int]] = {
        row["rule"]: (row["auto"], row["pending"], row["failed"])
        for row in Proposal.objects.filter(rule__in=rules)
        .values("rule")
        .annotate(
            auto=Count(
                "pk",
                filter=Q(decision_kind=Proposal.DecisionKind.AUTO, created_at__gte=since),
            ),
            pending=Count("pk", filter=Q(status=Proposal.Status.PENDING)),
            failed=Count("pk", filter=Q(status=Proposal.Status.FAILED, created_at__gte=since)),
        )
    }
    out: list[tuple[Rule, Stats]] = []
    for rule in rules:
        total, run_failed = runs.get(rule.pk, (0, 0))
        auto, pending, failed = proposals.get(rule.pk, (0, 0, 0))
        stats = Stats(runs_7d=total, auto_7d=auto, pending=pending, failed_7d=run_failed + failed)
        out.append((rule, stats))
    return out
