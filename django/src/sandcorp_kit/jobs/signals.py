"""`jobs.run.failed`(spec/events.md). 실행이 failed·timeout 으로 끝난 트랜잭션 안에서 보낸다."""

from django.dispatch import Signal

# 인자: run(JobRun)
run_failed = Signal()
