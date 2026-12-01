"""storage 오류(spec/modules/core.md 「오류 계약표」의 storage 행)."""

from __future__ import annotations

from sandcorp_kit.core.errors import Conflict, Rejected


class UploadRejected(Rejected):
    """올리기 시작 거부 — purpose·크기·형식·해시가 정책 밖이다. `fields` 에 칸별 코드."""

    code = "upload_rejected"


class UploadMismatch(Conflict):
    """`complete` 때 임시 객체가 선언과 다르다 — ready 되지 않는다. `extra.reason` ∈
    missing·size·sha256·content_type·changed(서버 복사 조건 실패·재확인 불일치)."""

    code = "upload_mismatch"
