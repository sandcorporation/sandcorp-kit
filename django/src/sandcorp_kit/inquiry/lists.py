"""관리 목록 정의 — 종류·상태·접수 기간·접수자로만 거른다.

이름·이메일·전화·본문은 봉인한 열이라 출력(마스킹)에만 있고 검색·필터·정렬에는 없다
(쓰면 400 `invalid_filter`). 본문 검색 `q` 도 없다."""

from sandcorp_kit.core.listing import ListSpec
from sandcorp_kit.inquiry.models import Inquiry

INQUIRIES = ListSpec(
    Inquiry,
    fields=["kind", "status", "received_at", "submitter_sub", "name", "email", "phone", "body"],
    filters={
        "kind": ["exact", "in"],
        "status": ["exact", "in"],
        "received_at": ["gte", "lte"],
        "submitter_sub": ["exact"],
    },
    sorts=["received_at", "kind", "status"],
    default_sort=["-received_at"],
)
