"""privacy 주기 작업 — `kit_jobs` 가 있으면 자동 등록(spec/modules/privacy.md 「접속기록」)."""

from sandcorp_kit.jobs.registry import JobContext, periodic
from sandcorp_kit.privacy import access, retention


@periodic("privacy.access_log.purge", cron="20 3 * * *", scope="tenant", missed="run_once")
def purge_access_log(run: JobContext) -> str:
    """보관 기간(기본 1년)이 지난 접속기록의 앞쪽을 지우고 사슬 닻을 옮긴다."""
    return f"purged={access.purge_expired()}"


@periodic("privacy.retention.purge", cron="40 3 * * *", scope="tenant", missed="run_once")
def purge_retention(run: JobContext) -> str:
    """등록된 보관 정책(`retention.register`) 마다 기한 지난 정보주체를 파기하고, 법정 보관 기간이
    끝난 행을 파기한다. 파기 원장 쓰기가 실패하면 그 정책은 아무 것도 지우지 않고 실패로 남는다."""
    done = {name: retention.run_policy(policy) for name, policy in retention.policies().items()}
    released = retention.release_holds()
    return f"purged={sum(done.values())} released={released}"
