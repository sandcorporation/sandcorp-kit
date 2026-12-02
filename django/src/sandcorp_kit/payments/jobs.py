"""결제 주기 작업 — `kit_jobs` 가 깔려 있으면 자동 등록된다(spec/modules/payments.md 「재조회」)."""

from sandcorp_kit.jobs.registry import JobContext, periodic
from sandcorp_kit.payments import service, settlement


@periodic("payments.refetch", cron="*/10 * * * *", scope="tenant", missed="skip")
def refetch(run: JobContext) -> dict[str, int]:
    """미확정 결제(pending·waiting_deposit·unknown)와 확정 못 한 환불을 PG 에서 다시 조회한다."""
    report = service.refetch_open()
    return {"checked": report.checked, "changed": report.changed, "stuck": report.stuck}


@periodic("payments.settlement.close", cron="0 3 1 * *", scope="tenant", missed="run_once")
def close_month(run: JobContext) -> dict[str, int]:
    """매월 1일 새벽(정산 시간대) 지난달 정산 기간을 열고 닫는다."""
    report = settlement.close_due()
    return {"opened": report.opened, "closed": report.closed, "resumed": report.resumed}


@periodic("payments.settlement.sweep", cron="30 * * * *", scope="tenant", missed="skip")
def sweep_closing(run: JobContext) -> dict[str, int]:
    """끝났는데 아직 안 닫힌 기간(닫는 중에 죽은 것 포함)을 닫는다 — 월 마감 작업이 놓친 것 소탕."""
    report = settlement.sweep()
    return {"closed": report.closed, "resumed": report.resumed}
