"""PG 응답에서 저장해도 되는 칸만 남긴다(`Payment.raw`) — 허용 목록 방식이라 새 칸은 기본 제외."""

from __future__ import annotations

from collections.abc import Mapping

from sandcorp_kit.payments.gateway import JSON

_TOP = ("status", "method", "requestedAt", "approvedAt", "totalAmount", "balanceAmount", "currency")
_CARD = ("issuerCode", "acquirerCode", "cardType", "ownerType", "installmentPlanMonths")
_CANCEL = ("cancelAmount", "cancelReason", "canceledAt", "cancelStatus")


def mask_toss(body: Mapping[str, object]) -> dict[str, JSON]:
    """토스 `Payment` 객체 → 허용 칸만. 카드 번호·`secret`·결제 키·주문명·구매자 정보는 버린다."""
    kept: dict[str, JSON] = {k: _scalar(body[k]) for k in _TOP if k in body}
    card = body.get("card")
    if isinstance(card, Mapping):
        kept["card"] = {k: _scalar(card[k]) for k in _CARD if k in card}
    cancels = body.get("cancels")
    if isinstance(cancels, list):
        kept["cancels"] = [
            {k: _scalar(c[k]) for k in _CANCEL if k in c} for c in cancels if isinstance(c, Mapping)
        ]
    return kept


def _scalar(value: object) -> JSON:
    if value is None or isinstance(value, bool | int | float | str):
        return value
    return str(value)
