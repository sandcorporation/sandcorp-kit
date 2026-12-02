"""문서 오류(spec/modules/core.md 「오류 계약표」의 documents 행)."""

from __future__ import annotations

from collections.abc import Mapping

from sandcorp_kit.core.errors import Conflict, FieldErrors, NeedsHuman, Rejected


class RenderFailed(NeedsHuman):
    """PDF 를 만들지 못했다(500). `extra.reason` ∈ timeout·memory·crashed·render_error·output·
    font_fallback·file·unavailable — 같은 입력이면 같은 결과라 자동 재시도로 풀리지 않는다.
    본문에는 템플릿·데이터 조각을 싣지 않는다."""

    code = "render_failed"

    def __init__(
        self,
        reason: str,
        message: str = "",
        *,
        fields: FieldErrors | None = None,
        extra: Mapping[str, str] | None = None,
    ) -> None:
        super().__init__(
            message or "문서 PDF 를 만들지 못했다",
            fields=fields,
            extra={**(extra or {}), "reason": reason},
        )
        self.reason = reason


class UnknownTemplate(Rejected):
    """등록하지 않은 템플릿 key·판이다."""

    code = "unknown_template"


class DocumentConflict(Conflict):
    """문서를 이 상태·값으로 다룰 수 없다. `extra.reason` ∈ state(전이 불가)·void(무효 문서의
    멱등 키)·key(같은 멱등 키에 다른 종류)·number(번호 겹침 — 일어나면 안 된다). 서명 요청에서는
    closed(이미 끝난 요청)·expired(만료)·stale(문서가 다시 발행·무효 처리됨)·locked(코드 5회 틀림)·
    rate_limited(코드 재발송 한도)·no_code(받은 코드가 없거나 만료)·not_viewed(문서를 아직 안 봄)·
    tampered(원본 PDF 가 요청에 묶인 해시와 다름)."""

    code = "document_conflict"
