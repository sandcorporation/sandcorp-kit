"""사용량 주기 작업 — `kit_jobs` 가 깔려 있으면 자동 등록된다(spec/modules/usage.md 「정리」)."""

from sandcorp_kit.jobs.registry import JobContext, periodic
from sandcorp_kit.usage import reservation


@periodic("usage.expire", cron="*/5 * * * *", scope="tenant", missed="skip")
def expire(run: JobContext) -> str:
    """시한이 지난 열린 예약을 예약액으로 확정하고 카운터와 열린 예약을 대조한다."""
    report = reservation.expire()
    return (
        f"expired={report.expired} skipped={report.skipped} failed={report.failed} "
        f"mismatches={len(report.mismatches)}"
    )


@periodic("usage.prune", cron="10 3 * * *", scope="tenant", missed="run_once")
def prune(run: JobContext) -> str:
    """창이 끝난 지 2일 넘은 카운터 행을 지운다."""
    return f"pruned={reservation.prune()}"
