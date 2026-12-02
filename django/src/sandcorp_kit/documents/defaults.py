"""내장 템플릿 — 견적서(`quote`)·정산서(`settlement`)·계약서(`contract`).

앱이 같은 key 로 더 높은 판을 등록해 바꾼다.
"""

from __future__ import annotations

from sandcorp_kit.documents.templates import BUILTIN, DocumentTemplate, template


def _read(name: str) -> str:
    return (BUILTIN / name).read_text(encoding="utf-8")


QUOTE = template(
    DocumentTemplate(
        key="quote",
        version=1,
        title="견적서",
        number_prefix="Q",
        html=_read("quote.html"),
        required=("customer", "issuer", "lines"),
        file_fields=("logo",),
    )
)
SETTLEMENT = template(
    DocumentTemplate(
        key="settlement",
        version=1,
        title="정산서",
        number_prefix="S",
        html=_read("settlement.html"),
        required=("period", "issuer", "lines"),
        file_fields=("logo",),
    )
)
CONTRACT = template(
    DocumentTemplate(
        key="contract",
        version=1,
        title="계약서",
        number_prefix="C",
        html=_read("contract.html"),
        required=("title", "customer", "issuer", "clauses"),
        file_fields=("logo",),
    )
)
