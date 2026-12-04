"""데모 시나리오 — 데모 관리 화면이 상태 열을 고치게 두지 않는다(E121 이 조용하다).

상태 쓰기 정적 검사는 `tests/shared/test_check_transitions.py` 와 CI 가 돌린다.
"""

from django.core.checks import run_checks


def test_demo_has_no_editable_state_admin() -> None:
    assert [m.id for m in run_checks() if m.id == "kit_core.E121"] == []
