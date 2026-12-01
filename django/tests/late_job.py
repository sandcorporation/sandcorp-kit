"""시험 모듈 — 앱 적재 뒤 처음 import 되는 `@periodic`(지연 등록 흉내)."""

from sandcorp_kit.jobs.registry import JobContext, periodic


@periodic("demo.late", scope="global")
def late(run: JobContext) -> None:
    return None
