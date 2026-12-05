"""데모 시나리오 — 옛 평문 문의 표를 문의함으로 옮기는 일회 명령(inquiry.md 「앱 이전 길」).

옛 앱의 표(`LegacyInquiry`)에 이름·이메일·전화·본문이 평문으로 있다. `import_legacy_inquiries`
를 돌리면 새 표는 모두 암호문이고 평문 본문이 어느 열에도 없으며, 시각·종류·상태(처리 시각 →
answered)는 그대로다. 두 번 돌려도 행 수가 같고 사건·알림은 0이다. 고칠 행은 그 행만 거부되고
나머지는 계속된다.
"""

from __future__ import annotations

import io
from datetime import UTC, datetime

import pytest
from booking.models import LegacyInquiry
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection

from sandcorp_kit.audit.models import AuditEvent
from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.errors import NotPermitted
from sandcorp_kit.core.models import Membership, Outbox, Tenant
from sandcorp_kit.inquiry.models import Inquiry
from sandcorp_kit.notify.models import Message
from sandcorp_kit.privacy import access
from sandcorp_kit.privacy.models import AccessLog
from tests.lean_seed import lean_demo_seed
from tests.people import login
from tests.shared_rows import shared_fixture

pytestmark = pytest.mark.django_db

HANBIT = {"X-Tenant": "hanbit"}
NOW = datetime(2026, 12, 1, 3, 0, tzinfo=UTC)
ASKED = datetime(2026, 9, 3, 1, 30, tzinfo=UTC)
HANDLED = datetime(2026, 9, 4, 5, 0, tzinfo=UTC)
BODY = "화요일 보강 수업 시간이 바뀌었나요? 학부모 연락 부탁드립니다."


def _legacy() -> list[LegacyInquiry]:
    return [
        LegacyInquiry.objects.create(
            name="김하나",
            email="hana@parents.test",
            phone="010-1234-5678",
            category="일반",
            message=BODY,
            created_at=ASKED,
            handled_at=HANDLED,
        ),
        LegacyInquiry.objects.create(
            name="박둘",
            email="dul@parents.test",
            phone="",
            category="결제",
            message="수강료 영수증을 다시 받고 싶어요",
            created_at=datetime(2026, 10, 12, 8, 0, tzinfo=UTC),
        ),
    ]


def _build_seeded() -> list[LegacyInquiry]:
    lean_demo_seed("pw-for-test")
    return _legacy()


seeded = shared_fixture(_build_seeded, name="seeded")  # 시드는 모듈에서 한 번 — 시험마다 되돌린다


def _run(actor: str = "owner") -> str:
    out = io.StringIO()
    with use_clock(FixedClock(NOW)):
        call_command("import_legacy_inquiries", tenant="hanbit", actor=actor, stdout=out)
    return out.getvalue()


def _raw_text() -> str:
    with connection.cursor() as cursor:
        cursor.execute("SELECT * FROM kit_inquiry_inquiry")
        return "\n".join(str(value) for row in cursor.fetchall() for value in row)


def _hanbit() -> Tenant:
    return Tenant.objects.get(slug="hanbit")


def test_command_imports_everything_sealed_and_keeps_the_history(
    seeded: list[LegacyInquiry],
) -> None:
    assert "imported=2 skipped=0 rejected=0" in _run()
    stored = _raw_text()
    for plain in ("김하나", "hana@parents.test", "010-1234-5678", BODY, "수강료 영수증", "박둘"):
        assert plain not in stored  # 어느 열에도 평문이 없다
    assert stored.count("enc1:") >= 7  # 이름·이메일·본문(+전화) 모두 암호문
    with with_tenant(_hanbit()):
        rows = {r.external_ref: r for r in Inquiry.objects.all()}
        first, second = rows[str(seeded[0].pk)], rows[str(seeded[1].pk)]
        assert (first.kind, first.status) == ("general", "answered")
        assert (first.received_at, first.answered_at, first.closed_at) == (ASKED, HANDLED, None)
        assert first.body == BODY  # 풀면 옛 값 그대로
        assert (second.kind, second.status) == ("payment", "open")
        assert second.answered_at is None


def test_an_old_row_with_only_a_free_text_contact_is_imported_sealed(
    seeded: list[LegacyInquiry],
) -> None:
    only = LegacyInquiry.objects.create(
        name="정셋",
        contact="카톡 jung_set / +82 10-5555-0000 (내선 3)",
        category="일반",
        message="이메일도 전화도 없이 연락처 글만 있는 옛 문의",
        created_at=ASKED,
    )
    assert "imported=3 skipped=0 rejected=0" in _run()
    assert "jung_set" not in _raw_text()  # 원문도 봉인
    with with_tenant(_hanbit()):
        row = Inquiry.objects.get(external_ref=str(only.pk))
        assert (row.email, row.phone, row.contact) == ("", "", only.contact)


def test_second_run_keeps_the_rows_and_writes_no_events_or_mail(
    seeded: list[LegacyInquiry],
) -> None:
    queued = Outbox.objects.count()  # 데모 씨앗이 쌓은 것 — 가져오기는 더하지 않는다
    _run()
    after_first = _raw_text()
    assert "imported=0 skipped=2 rejected=0" in _run()
    assert _raw_text() == after_first  # 건너뛴 행은 바뀌지 않는다
    with with_tenant(_hanbit()):
        assert Inquiry.objects.count() == 2
        assert Message.objects.count() == 0
        assert AuditEvent.objects.filter(action="inquiry.imported").count() == 2
        assert not AuditEvent.objects.filter(action__startswith="inquiry.inquiry").exists()
        assert AccessLog.objects.filter(action="import").count() == 2
    assert Outbox.objects.count() == queued  # 접수·처리 사건이 없다


def test_actor_without_the_import_scope_is_refused_and_nothing_is_written(
    seeded: list[LegacyInquiry],
) -> None:
    with pytest.raises(NotPermitted):
        _run(actor="viewer")
    with with_tenant(_hanbit()):
        assert Inquiry.objects.count() == 0
        assert not AccessLog.objects.filter(action="import").exists()


def test_imported_rows_show_in_the_list_masked_and_leave_an_access_line(
    seeded: list[LegacyInquiry],
) -> None:
    _run()
    owner = login(Membership.objects.get(tenant__slug="hanbit", user__username="owner"))
    response = owner.get("/kit/inquiry/", headers=HANBIT)
    assert response.status_code == 200
    shown = response.json()
    text = str(shown)
    assert BODY not in text and "hana@parents.test" not in text
    assert len(shown["items"]) == 2
    with with_tenant(_hanbit()):
        assert AccessLog.objects.filter(action="view").count() == 1
        assert access.verify() == (3, None)  # 가져온 두 줄 + 열람 한 줄이 한 사슬


def test_a_bad_row_is_rejected_alone_and_reported(seeded: list[LegacyInquiry]) -> None:
    bad = LegacyInquiry.objects.create(
        name="최셋",
        email="not-an-email",
        category="없는분류",
        message="분류와 이메일이 틀린 행",
        created_at=ASKED,
    )
    out = io.StringIO()
    with pytest.raises(CommandError, match="1건이 거부됐다"), use_clock(FixedClock(NOW)):
        call_command("import_legacy_inquiries", tenant="hanbit", actor="owner", stdout=out)
    assert "imported=2 skipped=0 rejected=1" in out.getvalue()
    assert f"legacy#{bad.pk}" in out.getvalue()
    with with_tenant(_hanbit()):
        assert Inquiry.objects.count() == 2  # 고칠 행만 빠지고 나머지는 들어갔다
        assert not Inquiry.objects.filter(external_ref=str(bad.pk)).exists()
    bad.email, bad.category = "set@parents.test", "일반"
    bad.save()  # 옛 데이터를 고쳐 다시 돌린다
    assert "imported=1 skipped=2 rejected=0" in _run()
