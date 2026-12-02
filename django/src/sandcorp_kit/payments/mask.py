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


_PORTONE_TOP = ("status", "statusChangedAt", "requestedAt", "paidAt", "currency")
_PORTONE_AMOUNT = ("total", "taxFree", "vat", "supply", "discount", "paid", "cancelled")
_PORTONE_CARD = ("publisher", "issuer", "brand", "type", "ownerType")
_PORTONE_CANCEL = ("totalAmount", "reason", "cancelledAt", "status")


def mask_portone(body: Mapping[str, object]) -> dict[str, JSON]:
    """포트원 `Payment` 객체 → 허용 칸만. 카드 번호·BIN·구매자·주문명·`pgResponse` 는 버린다."""
    kept: dict[str, JSON] = {k: _scalar(body[k]) for k in _PORTONE_TOP if k in body}
    amount = body.get("amount")
    if isinstance(amount, Mapping):
        kept["amount"] = {k: _scalar(amount[k]) for k in _PORTONE_AMOUNT if k in amount}
    method = body.get("method")
    if isinstance(method, Mapping):
        kept["method"] = _scalar(method.get("type"))
        card = method.get("card")
        if isinstance(card, Mapping):
            kept["card"] = {k: _scalar(card[k]) for k in _PORTONE_CARD if k in card}
    cancels = body.get("cancels")
    if isinstance(cancels, list):
        kept["cancels"] = [
            {k: _scalar(c[k]) for k in _PORTONE_CANCEL if k in c}
            for c in cancels
            if isinstance(c, Mapping)
        ]
    return kept


def _scalar(value: object) -> JSON:
    if value is None or isinstance(value, bool | int | float | str):
        return value
    return str(value)
