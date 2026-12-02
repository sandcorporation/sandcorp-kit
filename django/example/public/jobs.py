"""공개 데모 주기 작업 — 매일 04:00 KST 초기화, 10분마다 만료 방문자·카운터 정리."""

from public import conf, limits, memory, reset
from sandcorp_kit.jobs.registry import JobContext, periodic


@periodic("demo.public.reset", cron=conf.RESET_CRON, tz=conf.RESET_TZ, scope="global")
def daily_reset(run: JobContext) -> str:
    if not conf.enabled():
        return "skipped=not_public"
    visitors = reset.reset_all()["visitors"]
    return f"visitors={visitors} bytes={memory.reclaim()}"


@periodic("demo.public.sweep", cron="*/10 * * * *", scope="global")
def sweep(run: JobContext) -> str:
    if not conf.enabled():
        return "skipped=not_public"
    visitors = reset.sweep_expired()
    return f"visitors={visitors} counters={limits.purge_expired()} bytes={memory.reclaim()}"
