"""MCP 주기 작업 — `kit_jobs` 가 깔려 있으면 자동 등록된다(spec/modules/mcp.md 「확인 토큰」)."""

from sandcorp_kit.jobs.registry import JobContext, periodic
from sandcorp_kit.mcp import confirm


@periodic("mcp.purge_confirm_tokens", cron="30 3 * * *", scope="global", missed="run_once")
def purge_confirm_tokens(run: JobContext) -> str:
    """만료가 지난 사용한 confirm_token 기록을 지운다(지워도 그 토큰은 `expired` 로 거부된다)."""
    return f"deleted={confirm.purge_used()}"
