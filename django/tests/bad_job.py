"""시험 모듈 — `validate` 를 어기는 `@periodic`(음수 재시도, 앱 적재 때 틀린 선언 흉내)."""

from sandcorp_kit.jobs.registry import JobContext, periodic


@periodic("demo.bad", scope="global", retries=-1)
def bad(run: JobContext) -> None:
    return None
