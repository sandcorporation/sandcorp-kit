"""audit 주기 작업 — `kit_jobs` 가 있으면 자동 등록(spec/modules/audit.md 「보관 기간」)."""

from sandcorp_kit.audit import retention
from sandcorp_kit.jobs.registry import JobContext, periodic


# 전역 — 테넌트가 없는 행과 지워진 테넌트의 행은 테넌트별 회차로는 닿지 않는다. 밀린 것이 많으면
# 오래 걸리고, 끊겨도 커밋한 묶음은 남으니 다시 돈다.
@periodic(
    "audit.events.purge",
    cron="50 3 * * *",
    scope="global",
    missed="run_once",
    timeout=3600,
    retries=1,
)
def purge_audit_events(run: JobContext) -> str:
    """보관 기간(`AUDIT.RETENTION`)이 지난 감사·보안 기록을 지운다. 없으면 지우지 않는다."""
    done = retention.purge_expired()
    return f"purged={done.removed} broken={len(done.broken)}"
