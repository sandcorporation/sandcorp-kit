"""privacy 주기 작업 — `kit_jobs` 가 있으면 자동 등록(spec/modules/privacy.md 「접속기록」)."""

from sandcorp_kit.jobs.registry import JobContext, periodic
from sandcorp_kit.privacy import access


@periodic("privacy.access_log.purge", cron="20 3 * * *", scope="tenant", missed="run_once")
def purge_access_log(run: JobContext) -> str:
    """보관 기간(기본 1년)이 지난 접속기록의 앞쪽을 지우고 사슬 닻을 옮긴다."""
    return f"purged={access.purge_expired()}"
