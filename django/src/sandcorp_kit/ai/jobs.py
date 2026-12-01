"""AI 주기 작업 — `kit_jobs` 가 깔려 있으면 자동 등록된다(spec/modules/ai.md 「비용」)."""

from sandcorp_kit.ai import budget
from sandcorp_kit.jobs.registry import JobContext, periodic


@periodic("ai.settle_stale", cron="*/5 * * * *", scope="tenant", missed="skip")
def settle_stale(run: JobContext) -> str:
    """15분 넘게 정산 안 된 예약을 최대 비용으로 확정한다."""
    return f"settled={budget.settle_stale()}"
