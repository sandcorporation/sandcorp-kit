"""입구: `ai.actions.version_of` — 봉인한 열이 있는 행의 판.

봉인한 열의 직렬화 값은 봉인할 때마다 달라진다(nonce). 판은 풀어 쓴 값으로 만들어야
같은 행을 두 번 읽어도 같고, 내용이 바뀌면 달라진다.
"""

from __future__ import annotations

from sandcorp_kit.ai import actions
from sandcorp_kit.inquiry.models import Inquiry
from tests.inquiry_helpers import Sites, lost_k1, store


def _row(pk: str) -> Inquiry:
    return Inquiry.objects.get(pk=pk)


def test_same_row_has_the_same_version_after_a_resave(in_hanbit: Sites) -> None:
    pk = store(in_hanbit.hanbit)
    before = actions.version_of(_row(pk))
    row = _row(pk)
    row.save()  # 봉인을 새로 한다 — 암호문 바이트는 달라진다
    assert actions.version_of(_row(pk)) == before


def test_changing_a_sealed_column_changes_the_version(in_hanbit: Sites) -> None:
    pk = store(in_hanbit.hanbit)
    before = actions.version_of(_row(pk))
    row = _row(pk)
    row.body = "다른 내용"
    row.save()
    assert actions.version_of(_row(pk)) != before


def test_unreadable_column_uses_its_raw_value(in_hanbit: Sites) -> None:
    pk = store(in_hanbit.hanbit)
    with lost_k1():
        first = actions.version_of(_row(pk))
        assert first == actions.version_of(_row(pk))
        assert first.startswith("h")
