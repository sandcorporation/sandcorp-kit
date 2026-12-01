"""데모 예약 작업 — `kit_jobs` 가 앱마다 `jobs.py` 를 찾아 등록한다."""

from booking import services
from sandcorp_kit.jobs.registry import JobContext, periodic


@periodic("booking.expire_unpaid", cron="0 2 * * *", tz="Asia/Seoul", scope="tenant")
def expire_unpaid(run: JobContext) -> str:
    """매일 02:00(서울) 학원마다: 신청 뒤 2일 넘게 결제(확정)되지 않은 예약을 만료한다.

    기준 시각은 회차(`scheduled_for`) — 늦게 돌거나 다시 돌아도 같은 예약만 만료한다.
    """
    return f"expired={services.expire_unpaid(run.scheduled_for - services.EXPIRE_AFTER)}"
