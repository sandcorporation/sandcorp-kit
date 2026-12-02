"""결제 주기 작업 — `kit_jobs` 가 깔려 있으면 자동 등록된다(spec/modules/payments.md 「재조회」)."""

from sandcorp_kit.jobs.registry import JobContext, periodic
from sandcorp_kit.payments import service


@periodic("payments.refetch", cron="*/10 * * * *", scope="tenant", missed="skip")
def refetch(run: JobContext) -> dict[str, int]:
    """미확정 결제(pending·waiting_deposit·unknown)와 확정 못 한 환불을 PG 에서 다시 조회한다."""
    report = service.refetch_open()
    return {"checked": report.checked, "changed": report.changed, "stuck": report.stuck}
