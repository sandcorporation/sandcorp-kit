"""데모 승인 큐 동작 — `kit_ai` 가 앱마다 `actions.py` 를 읽는다."""

from booking import (
    inquiries,  # noqa: F401 — `inquiry.reply` 등록
    payments,  # noqa: F401 — `payments.refund` 등록
)
