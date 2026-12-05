"""표시 라벨 — 조사 고르기·연결 권한 범위·동작 이름·이력 표시값(키트 단위)."""

from typing import Any

import pytest
from booking.models import READ_CONTACT, Booking, Course, Student

from sandcorp_kit.ai import actions
from sandcorp_kit.ai.connections import Connection, shown
from sandcorp_kit.ai.labels import label, ro
from sandcorp_kit.ai.serialize import action_label
from sandcorp_kit.audit.history import _related_display, _Shower
from sandcorp_kit.audit.tracking import label_of, tracked_by_label
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.ext.testing import for_this_test
from sandcorp_kit.core.models import Tenant


def _labels(settings: Any, own: dict[str, str]) -> None:
    kit: dict[str, Any] = dict(settings.SANDCORP_KIT)
    kit["AI"] = {**kit.get("AI", {}), "LABELS": own}
    settings.SANDCORP_KIT = kit


@pytest.mark.parametrize(
    ("word", "particle"),
    [
        ("이메일", "로"),  # 받침 없음
        ("카카오 알림톡", "으로"),  # 받침 있음
        ("메일", "로"),  # ㄹ받침
        ("문자(LMS)", "로"),  # 괄호 끝 → 괄호 앞 「자」
        ("알림톡(카카오)", "으로"),  # 괄호 끝 → 괄호 앞 「톡」
        ("Slack", None),  # 영문 끝 → 모름
        ("채널 2", None),  # 숫자 끝 → 모름
        ("", None),
    ],
)
def test_ro_picks_particle_by_final_consonant(word: str, particle: str | None) -> None:
    assert ro(word) == particle


def _conn(kind: str, name: str, scopes: list[str] | None = None, **detail: object) -> Connection:
    return Connection(kind=kind, name=name, status="fake", scopes=scopes or [], detail=detail)


def test_notify_abilities_use_particle_or_josa_free_form(settings: Any) -> None:
    _labels(settings, {"slack": "Slack"})
    assert shown(_conn("notify", "alimtalk"))["abilities"] == ["카카오 알림톡으로 알림 보내기"]
    assert shown(_conn("notify", "email"))["abilities"] == ["이메일로 알림 보내기"]
    assert shown(_conn("notify", "lms"))["abilities"] == ["문자(LMS)로 알림 보내기"]
    assert shown(_conn("notify", "slack"))["abilities"] == ["알림 보내기 · Slack"]


def test_shown_labels_kind_status_and_name(settings: Any) -> None:
    _labels(settings, {})
    c = shown(_conn("notify", "alimtalk"))
    assert (c["label"], c["kind_label"], c["status_label"]) == (
        "카카오 알림톡",
        "알림",
        "시험 연결",
    )
    assert shown(_conn("notify", "pigeon"))["label"] == "pigeon"  # 모르는 이름은 코드 그대로


def test_mcp_abilities_are_scope_labels(settings: Any) -> None:
    _labels(settings, {"booking.read": "예약 보기"})
    c = shown(_conn("mcp", "claude", ["booking.read", "booking.write"]))
    assert c["abilities"] == ["예약 보기", "booking.write"]


def test_ai_abilities_are_purposes(settings: Any) -> None:
    _labels(settings, {"summary": "일일 요약"})
    c = shown(_conn("ai", "fake", purposes=["summary"]))
    assert c["abilities"] == ["일일 요약 작성"]
    assert c["label"] == "시험용 AI"


def test_label_prefers_app_setting(settings: Any) -> None:
    _labels(settings, {"alimtalk": "알림톡"})
    assert label("alimtalk", "channel") == "알림톡"


def _noop(ctx: Any, payload: Any) -> None:
    return None


def test_action_label_falls_back_to_description_then_key(settings: Any) -> None:
    _labels(settings, {"test.labels.named": "이름 붙은 동작"})
    for_this_test(actions.ACTIONS.override({}))
    actions.register(
        actions.Action(
            key="test.labels.described", scope="booking.read", execute=_noop, description="설명"
        )
    )
    actions.register(actions.Action(key="test.labels.bare", scope="booking.read", execute=_noop))
    assert action_label("test.labels.named") == "이름 붙은 동작"
    assert action_label("test.labels.described") == "설명"
    assert action_label("test.labels.bare") == "test.labels.bare"  # 설명이 비면 키
    assert action_label("test.labels.unknown") == "test.labels.unknown"


@pytest.mark.django_db
class TestShower:
    @pytest.fixture
    def hanbit(self) -> Tenant:
        return Tenant.objects.create(slug="hanbit", name="한빛")

    def _shower(self, held: frozenset[str] = frozenset()) -> _Shower:
        tracked = tracked_by_label(label_of(Booking))
        assert tracked is not None
        return _Shower(tracked, held)

    def test_choice_bool_empty_and_missing_fk(self, hanbit: Tenant) -> None:
        with with_tenant(hanbit):
            show = self._shower()
            assert show("status", "confirmed") == str(Booking.Status.CONFIRMED.label)
            assert show("memo", "") is None
            assert show("memo", None) is None
            assert show("course", 999999) == "999999"  # 대상 없음 → pk
            assert show("nope", True) == "True"  # 모르는 필드는 값 그대로

    def test_fk_uses_declared_display_field(self, hanbit: Tenant) -> None:
        with with_tenant(hanbit):
            math = Course.objects.create(name="심화 수학")
            assert self._shower()("course", math.pk) == "심화 수학"

    def test_bool_is_yes_no(self, hanbit: Tenant) -> None:
        with with_tenant(hanbit):
            show = self._shower()
            assert show("memo", True) == "예"
            assert show("memo", False) == "아니오"


@pytest.mark.django_db
def test_fk_display_never_leaks_protected_str(monkeypatch: pytest.MonkeyPatch) -> None:
    hanbit = Tenant.objects.create(slug="hanbit", name="한빛")
    with with_tenant(hanbit):
        kim = Student.objects.create(name="가상 학생 김", phone="010-0000-1234")
        monkeypatch.setattr(Student, "__str__", lambda self: self.phone)
        # 표시 필드 선언 없음 → `__str__`(연락처) 대신 pk
        monkeypatch.delattr(Student, "kit_display")
        assert _related_display(Student, kim.pk, frozenset()) == str(kim.pk)
        # 표시 필드가 read_scope 필드 → 스코프 없으면 pk, 있으면 값
        monkeypatch.setattr(Student, "kit_display", "phone", raising=False)
        assert _related_display(Student, kim.pk, frozenset()) == str(kim.pk)
        # 읽을 수 있어도 개인정보 표시 필드는 목록·상세와 같은 마스킹을 거친다
        assert _related_display(Student, kim.pk, frozenset({READ_CONTACT})) == "010-****-1234"
        # secret 필드는 스코프가 있어도 pk
        monkeypatch.setattr(Student, "kit_display", "access_code_hash")
        assert _related_display(Student, kim.pk, frozenset({READ_CONTACT})) == str(kim.pk)


@pytest.mark.django_db
def test_fk_display_masks_pii_name_like_lists() -> None:
    hanbit = Tenant.objects.create(slug="hanbit", name="한빛")
    with with_tenant(hanbit):
        kim = Student.objects.create(name="가상 학생 김", phone="010-0000-1234")
        # 예약 처리 이력의 학생 칸 — 목록·상세 머리(`가*****김`)와 같은 글자
        assert _related_display(Student, kim.pk, frozenset()) == "가*****김"
