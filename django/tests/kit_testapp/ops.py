"""시험용 운영 설정 선언(`tests/core/test_core_ops.py`)."""

from datetime import timedelta

from sandcorp_kit.core.ops import Bool, Choice, Decimal, Duration, Int, Text, ops_setting

LIMIT = ops_setting("testapp.limit", Int(0, 100), default=10, scope="tenant", label="한도")
FEE = ops_setting(
    "testapp.fee_bps", Decimal(0, "99.99", 2), default="1.50", scope="tenant", label="수수료"
)
MAINTENANCE = ops_setting(
    "testapp.maintenance", Bool(), default=False, scope="global", label="점검"
)
MODE = ops_setting("testapp.mode", Choice(("a", "b")), default="a", scope="tenant", label="방식")
NOTE = ops_setting("testapp.note", Text(10), default="", scope="tenant", label="메모")
WINDOW = ops_setting(
    "testapp.window",
    Duration(timedelta(0), timedelta(hours=2)),
    default=timedelta(minutes=30),
    scope="tenant",
    label="기간",
)
HIDDEN = ops_setting(
    "testapp.hidden", Int(0, 9), default=1, scope="tenant", label="숨김", read_scope="audit.read"
)
