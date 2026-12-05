"""AI 주기 작업 — `kit_jobs` 가 깔려 있으면 자동 등록된다(spec/modules/ai.md 「비용」).

정산 안 된 예약의 확정은 사용량 모듈의 `usage.expire`(주기 작업)가 하고 ai 는 그 신호를 받는다
(`ai/apps.py` — `usage.reservation.expired` 구독).
"""

from sandcorp_kit.jobs.registry import JobContext, periodic


@periodic("ai.proposals", cron="* * * * *", scope="tenant", missed="skip")
def sweep_proposals(run: JobContext) -> dict[str, int]:
    """만료 표시, 남은 승인 실행, 임대가 끝난 `executing` 을 같은 멱등 키로 다시 실행."""
    from sandcorp_kit.ai import queue

    return queue.sweep()


@periodic("ai.rules", cron="* * * * *", scope="tenant", missed="skip")
def process_rules(run: JobContext) -> dict[str, int]:
    """규칙 걸림(`RuleRun`)을 처리한다 — AI 실행 → 제안 → auto 면 실행."""
    from sandcorp_kit.ai import rules

    return rules.process_due()
