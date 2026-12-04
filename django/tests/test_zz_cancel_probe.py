def test_deliberate_failure_for_cancel_check() -> None:
    raise AssertionError("첫 실패 취소 확인 — 되돌린다")
