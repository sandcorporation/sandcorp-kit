"""sheets 주기 작업 — `kit_jobs` 가 깔려 있으면 자동 등록된다(spec/modules/sheets.md 「보관」)."""

from sandcorp_kit.jobs.registry import JobContext, periodic
from sandcorp_kit.sheets import importing


@periodic("sheets.purge_imports", cron="40 3 * * *", scope="tenant", missed="run_once")
def purge_imports(run: JobContext) -> str:
    """보관 기간(기본 7일)이 지난 가져오기의 원본을 지운다(오류 파일도 더는 못 받는다)."""
    return f"purged={importing.purge_expired()}"
