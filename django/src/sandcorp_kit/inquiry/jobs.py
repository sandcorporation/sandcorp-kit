"""문의함 주기 작업 — `kit_jobs` 가 있으면 자동 등록."""

from sandcorp_kit.inquiry import attempts
from sandcorp_kit.jobs.registry import JobContext, periodic


@periodic("inquiry.attempts.purge", cron="10 3 * * *", scope="tenant", missed="run_once")
def purge_attempts(run: JobContext) -> str:
    """창이 끝난 접수 시도 행을 지운다."""
    return f"purged={attempts.purge_expired()}"
