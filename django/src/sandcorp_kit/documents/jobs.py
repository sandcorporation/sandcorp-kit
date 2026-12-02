"""문서 주기 작업 — `kit_jobs` 가 깔려 있으면 자동 등록된다.

(spec/modules/documents.md 「다시 그리기」)
"""

from sandcorp_kit.documents import service
from sandcorp_kit.jobs.registry import JobContext, periodic


@periodic("documents.render.retry", cron="*/10 * * * *", scope="tenant", missed="skip")
def retry_render(run: JobContext) -> dict[str, int]:
    """번호를 받고도 PDF 를 못 만든 `draft` 를 다시 그린다. 상한을 넘은 것은 `stuck` 으로만 센다."""
    report = service.retry_pending()
    return {
        "checked": report.checked,
        "issued": report.issued,
        "failed": report.failed,
        "stuck": report.stuck,
    }
