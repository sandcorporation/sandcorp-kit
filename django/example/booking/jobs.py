"""데모 예약 작업 — `kit_jobs` 가 앱마다 `jobs.py` 를 찾아 등록한다."""

from django.utils import timezone

from booking import automation, services
from sandcorp_kit.jobs.registry import JobContext, periodic


@periodic("booking.expire_unpaid", cron="0 2 * * *", tz="Asia/Seoul", scope="tenant")
def expire_unpaid(run: JobContext) -> str:
    """매일 02:00(서울) 학원마다: 신청 뒤 2일 넘게 결제(확정)되지 않은 예약을 만료한다.

    기준 시각은 회차(`scheduled_for`) — 늦게 돌거나 다시 돌아도 같은 예약만 만료한다.
    """
    return f"expired={services.expire_unpaid(run.scheduled_for - services.EXPIRE_AFTER)}"


@periodic("booking.unpaid_rule", cron="0 10 * * *", tz="Asia/Seoul", scope="tenant")
def unpaid_rule(run: JobContext) -> str:
    """매일 10:00: 신청 뒤 하루 넘게 확정 안 된 예약마다 `booking.unpaid`(규칙 「미납 독촉 초안」).

    예약마다 한 번만 걸린다(dedupe = 예약) — 다시 돌아도 초안이 겹치지 않는다.
    """
    return f"fired={automation.fire_unpaid(run.scheduled_for)}"


@periodic("booking.daily_rule", cron="0 8 * * *", tz="Asia/Seoul", scope="tenant")
def daily_rule(run: JobContext) -> str:
    """매일 08:00: 그날 현황으로 `booking.daily`(규칙 「일일 요약」). 회차마다 한 번."""
    day = timezone.localtime(run.scheduled_for).date()
    return f"fired={automation.fire_daily(day, run.idempotency_key)}"
