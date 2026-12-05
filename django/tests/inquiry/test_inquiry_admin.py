"""문의 관리 화면(`InquiryAdmin`, 규약: spec/modules/inquiry.md 「관리 화면」) — 읽기 전용·마스킹·
스코프·열람 기록.

admin 앱은 시험 설정에 없다 — `AdminSite` 를 직접 만들어(등록 없이) 요청을 `RequestFactory` 로
부르고, 응답의 `context_data["cl"]`(변경 목록)을 본다. 템플릿은 그리지 않는다.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import UTC, datetime
from typing import Any

import pytest
from django.conf import LazySettings
from django.contrib import admin
from django.contrib.admin.exceptions import DisallowedModelAdminLookup
from django.contrib.auth import get_user_model
from django.contrib.auth.models import AnonymousUser
from django.contrib.messages.storage.cookie import CookieStorage
from django.core.exceptions import PermissionDenied
from django.http import HttpRequest
from django.test import RequestFactory

from sandcorp_kit.audit.models import AuditEvent
from sandcorp_kit.core import worker
from sandcorp_kit.core.admin import ReadOnlyAdmin
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.encfields import UNREADABLE_MARKER
from sandcorp_kit.core.errors import NotPermitted, Rejected, TenantForbidden
from sandcorp_kit.inquiry.admin import InquiryAdmin, admin_principal
from sandcorp_kit.inquiry.models import SCOPE_HANDLE, SCOPE_READ, Inquiry
from sandcorp_kit.inquiry.service import Submission, answer, close, reply
from sandcorp_kit.notify.fake import FakeChannel
from sandcorp_kit.perm.models import Role
from sandcorp_kit.privacy import access
from sandcorp_kit.privacy.models import AccessLog
from tests.inquiry.conftest import QUIET
from tests.inquiry_helpers import (
    BODY,
    EMAIL,
    NAME,
    PHONE,
    PLAIN,
    Sites,
    inquiry_settings,
    lost_k1,
    principal,
    received,
    store,
)
from tests.inquiry_helpers import (
    CONTACT as CONTACT_TEXT,
)
from tests.people import member

pytestmark = pytest.mark.django_db

IP = "198.51.100.7"
CONTACT = "inquiry.read_contact"
SEALED = {"name", "email", "phone", "contact", "body"}
RAW = SEALED | {"name_idx", "email_idx", "phone_idx", "body_idx"}
User = get_user_model()


# --- 도우미 ---


def staff(sites: Sites, *scopes: str, name: str = "kim", django_perms: bool = True) -> Any:
    """그 스코프만 가진 직원(역할) — `django_perms` 면 Django 쪽 권한은 모두 가진 staff."""
    key = f"adm_{name}"
    Role.objects.create(tenant=sites.hanbit, key=key, name=key, scopes=sorted(scopes))
    user = member(sites.hanbit, name, key).user
    user.is_staff = user.is_superuser = django_perms
    user.save()
    return user


def model_admin() -> InquiryAdmin:
    site = admin.AdminSite()
    # admin 앱(로그 항목 표)이 없는 시험 설정 — 화면 공통 문맥만 비운다
    site.each_context = lambda request: {}  # type: ignore[method-assign]
    return InquiryAdmin(Inquiry, site)


def get(user: Any, **params: str) -> HttpRequest:
    request = RequestFactory().get("/", params)
    request.user = user
    return request


def post(user: Any, **data: object) -> HttpRequest:
    request = RequestFactory().post("/", data)
    request.user = user
    request._dont_enforce_csrf_checks = True  # type: ignore[attr-defined]
    request._messages = CookieStorage(request)  # type: ignore[attr-defined]
    return request


def listed(user: Any, **params: str) -> list[Inquiry]:
    response = model_admin().changelist_view(get(user, **params))
    assert response.status_code == 200
    return list(response.context_data["cl"].result_list)  # type: ignore[attr-defined]


def make(sites: Sites, count: int = 1, **fields: str) -> list[Inquiry]:
    with with_tenant(sites.hanbit):
        return [
            received(Submission(name=NAME, email=EMAIL, phone=PHONE, body=BODY, **fields), ip=IP)
            for _ in range(count)
        ]


def at(pk: str, when: datetime) -> None:
    Inquiry.objects.filter(pk=pk).update(received_at=when)


def logs(action: str) -> list[AccessLog]:
    return list(AccessLog.objects.filter(action=action).order_by("chain_seq"))


def no_plain(*things: object) -> None:
    dumped = repr(things)
    assert [p for p in (*PLAIN, "enc1:") if p in dumped] == []


@pytest.fixture(autouse=True)
def in_hanbit(sites: Sites) -> Any:
    with with_tenant(sites.hanbit):
        yield sites


# --- 읽기 전용·열 이름 ---


def test_admin_is_read_only_and_offers_only_the_two_handling_actions(sites: Sites) -> None:
    boss = staff(sites, SCOPE_READ, SCOPE_HANDLE, CONTACT)
    ma, request = model_admin(), get(boss)
    assert isinstance(ma, ReadOnlyAdmin)
    assert (
        ma.has_add_permission(request),
        ma.has_change_permission(request),
        ma.has_delete_permission(request),
    ) == (False, False, False)
    assert set(ma.get_actions(request)) == {
        "answer_selected",
        "close_selected",
    }


def columns(ma: InquiryAdmin, request: HttpRequest) -> Iterable[str]:
    """화면이 쓰는 모든 열 이름 — 칸·읽기 전용·검색·필터·정렬."""
    chosen = ma.get_list_filter(request)
    filters: list[object] = [f for f in chosen if isinstance(f, str)]
    filters += [f[0] for f in chosen if isinstance(f, tuple)]
    ordering = [str(c).lstrip("-") for c in ma.get_ordering(request)]
    found: list[str] = []
    for group in (
        ma.get_list_display(request),
        ma.get_fields(request),
        ma.get_readonly_fields(request),
        ma.get_search_fields(request),
        filters,
        ordering,
    ):
        found += [c for c in group if isinstance(c, str)]
    return found


def test_no_sealed_column_or_ciphertext_is_on_any_screen_surface(sites: Sites) -> None:
    boss = staff(sites, SCOPE_READ, SCOPE_HANDLE, CONTACT)
    ma, request = model_admin(), get(boss)
    used = set(columns(ma, request))
    assert used.isdisjoint(RAW)
    assert not ma.get_search_fields(request) and not (set(ma.exclude or ()) - SEALED)
    assert {
        "name_masked",
        "email_masked",
        "phone_masked",
        "contact_masked",
        "body_masked",
    } <= used
    assert set(ma.exclude or ()) == SEALED  # 폼에도 봉인 열이 없다


def test_without_the_contact_scope_the_contact_columns_are_gone(sites: Sites) -> None:
    reader = staff(sites, SCOPE_READ)
    ma, request = model_admin(), get(reader)
    used = set(columns(ma, request))
    assert used.isdisjoint({"name_masked", "email_masked", "phone_masked"})
    assert "body_masked" in used  # 본문은 마스킹한 채 연락처 스코프 없이도 본다
    full = set(columns(ma, get(staff(sites, SCOPE_READ, CONTACT, name="lee"))))
    assert {"name_masked", "email_masked", "phone_masked"} <= full


# --- 목록 ---


def test_list_shows_masked_values_and_logs_one_view_line(sites: Sites) -> None:
    make(sites, 2)
    boss = staff(sites, SCOPE_READ, CONTACT)
    rows = listed(boss)
    ma = model_admin()
    assert len(rows) == 2
    first = rows[0]
    assert (
        ma.name_masked(first),
        ma.email_masked(first),
        ma.phone_masked(first),
        ma.body_masked(first),
    ) == ("홍*동", "ho***@example.com", "010-****-5678", "***")
    assert ma.reply_status_display(first) == "none"
    (line,) = logs("view")
    assert (line.target_id, line.count) == ("", 2)
    assert line.detail == {"fields": ["name", "email", "phone", "contact", "body"]}
    assert line.user_id == str(boss.pk)
    no_plain(line.detail, [ma.body_masked(r) for r in rows])


def test_a_contact_only_inquiry_shows_the_masked_contact_and_never_the_text(sites: Sites) -> None:
    with with_tenant(sites.hanbit):
        received(Submission(name=NAME, body=BODY, contact=CONTACT_TEXT), ip=IP)
    boss = staff(sites, SCOPE_READ, CONTACT)
    (row,) = listed(boss)
    ma = model_admin()
    assert (ma.contact_masked(row), ma.email_masked(row), ma.phone_masked(row)) == ("***", "", "")
    assert "contact_masked" in columns(ma, get(boss))
    assert "contact_masked" not in columns(ma, get(staff(sites, SCOPE_READ, name="plain")))
    no_plain(ma.contact_masked(row), [log.detail for log in logs("view")])


def test_list_log_names_only_the_columns_the_scope_shows(sites: Sites) -> None:
    make(sites)
    listed(staff(sites, SCOPE_READ))
    (line,) = logs("view")
    assert line.detail == {"fields": ["body"]}


def test_unreadable_values_show_the_marker_and_never_ciphertext(sites: Sites) -> None:
    pk = store(sites.hanbit)
    boss = staff(sites, SCOPE_READ, CONTACT)
    ma = model_admin()
    with lost_k1():
        (row,) = listed(boss)
        shown = [ma.name_masked(row), ma.email_masked(row), ma.body_masked(row)]
    assert row.pk == pk
    assert shown == [UNREADABLE_MARKER] * 3
    no_plain(shown)


def test_the_list_holds_only_this_tenants_rows(sites: Sites) -> None:
    make(sites)
    with with_tenant(sites.dasom):
        received(Submission(name="다른", email="o@example.com", body="다솜 문의"), ip=IP)
    boss = staff(sites, SCOPE_READ)
    assert [r.body for r in listed(boss)] == [BODY]


# --- 거르기 ---


def test_filters_by_status_kind_reply_status_and_received_range(
    sites: Sites, settings: LazySettings, mail: FakeChannel
) -> None:
    settings.SANDCORP_KIT = inquiry_settings(
        limit=QUIET, KINDS=["general", "support"], REPLY_TEMPLATE="inquiry_reply"
    )
    one, two, three = make(sites, 2) + make(sites, kind="support")
    boss = staff(sites, SCOPE_READ, SCOPE_HANDLE)
    who = principal(sites.hanbit, SCOPE_HANDLE, sub="kim")
    answer(who, one.pk)
    close(who, two.pk)
    at(one.pk, datetime(2026, 1, 10, 9, 0, tzinfo=UTC))
    at(two.pk, datetime(2026, 2, 10, 9, 0, tzinfo=UTC))
    at(three.pk, datetime(2026, 3, 10, 9, 0, tzinfo=UTC))

    def pks(**params: str) -> list[str]:
        return sorted(r.pk for r in listed(boss, **params))

    assert pks(status__exact="answered") == [one.pk]
    assert pks(status__exact="closed") == [two.pk]
    assert pks(kind__exact="support") == [three.pk]
    assert pks(
        received_at__gte="2026-02-01 00:00:00+00:00", received_at__lt="2026-03-01 00:00:00+00:00"
    ) == [two.pk]
    # 답장 메일 — 보낸 답장이 실패한 문의만
    reply(who, three.pk, "안내드립니다", idempotency_key="k1")
    mail.fail = [Rejected("550 없는 주소")]
    worker.run_once("w")
    assert pks(reply_status="failed") == [three.pk]
    assert pks(reply_status="none") == sorted([one.pk, two.pk])
    assert pks(reply_status="bogus") == sorted([one.pk, two.pk, three.pk])
    (failed,) = [r for r in listed(boss, reply_status="failed")]
    assert model_admin().reply_status_display(failed) == "failed"


REFUSED = (
    "submitter_sub",
    "submitter_sub__exact",
    "body__isnull",
    "body__startswith",
    "name__startswith",
    "email__exact",
    "phone__contains",
    "contact__exact",
    "contact__icontains",
    "contact",
    "handled_by__exact",
    "status__startswith",
    "received_at__isnull",
    "received_at__year",
)


def test_the_admin_refuses_any_lookup_outside_kind_status_reply_and_received_range(
    sites: Sites,
) -> None:
    make(sites)
    boss = staff(sites, SCOPE_READ, SCOPE_HANDLE)
    for param in REFUSED:
        with pytest.raises(DisallowedModelAdminLookup):
            listed(boss, **{param: "False"})
    assert logs("view") == []  # 거부된 질의는 접속기록을 남기지 않는다


# --- 상세 ---


def test_detail_logs_one_view_line_with_the_target_and_shows_no_form(sites: Sites) -> None:
    (created,) = make(sites)
    make(sites)
    boss = staff(sites, SCOPE_READ, CONTACT)
    ma = model_admin()
    response = ma.changeform_view(get(boss), created.pk)
    assert response.status_code == 200
    assert response.context_data["original"].pk == created.pk  # type: ignore[attr-defined]
    (line,) = logs("view")
    assert (line.target_id, line.count) == (created.pk, 1)
    assert line.detail == {"fields": ["name", "email", "phone", "contact", "body"]}
    shown = response.context_data["adminform"].form.fields  # type: ignore[attr-defined]
    assert not shown  # 읽기 전용 — 입력 칸이 하나도 없다
    no_plain(line.detail)


def test_post_to_detail_and_add_are_refused_and_change_nothing(sites: Sites) -> None:
    (created,) = make(sites)
    boss = staff(sites, SCOPE_READ, SCOPE_HANDLE, CONTACT)
    ma = model_admin()
    with pytest.raises(PermissionDenied):
        ma.changeform_view(post(boss, body="고침", _save="저장"), created.pk)
    with pytest.raises(PermissionDenied):
        ma.changeform_view(post(boss, body="새로", _save="저장"))
    with pytest.raises(PermissionDenied):
        ma.delete_view(post(boss, post="yes"), created.pk)
    assert Inquiry.objects.get(pk=created.pk).body == BODY
    assert logs("view") == []


# --- 권한 ---


def test_staff_without_any_inquiry_scope_is_denied_with_a_security_record(sites: Sites) -> None:
    (created,) = make(sites)
    nobody = staff(sites, "perm.manage")
    ma = model_admin()
    assert not ma.has_module_permission(get(nobody))
    assert not ma.has_view_permission(get(nobody))
    with pytest.raises(NotPermitted):
        ma.changelist_view(get(nobody))
    with pytest.raises(NotPermitted):
        ma.changeform_view(get(nobody), created.pk)
    assert logs("view") == []
    denied = AuditEvent.objects.filter(kind=AuditEvent.Kind.SECURITY, result="denied")
    assert denied.exists()
    no_plain(list(denied.values("meta")))


def test_the_handle_scope_alone_does_not_open_the_list(sites: Sites) -> None:
    make(sites)
    only_handle = staff(sites, SCOPE_HANDLE)
    with pytest.raises(NotPermitted):
        model_admin().changelist_view(get(only_handle))


def test_kit_scope_is_not_enough_without_the_django_permission(sites: Sites) -> None:
    make(sites)
    plain = staff(sites, SCOPE_READ, SCOPE_HANDLE, CONTACT, django_perms=False)
    ma = model_admin()
    assert not ma.has_view_permission(get(plain))
    with pytest.raises(PermissionDenied):
        ma.changelist_view(get(plain))
    anonymous = get(AnonymousUser())
    assert not ma.has_view_permission(anonymous) and not ma.has_module_permission(anonymous)
    assert admin_principal(anonymous) is None


def test_the_principal_comes_from_the_user_and_has_the_scopes_of_the_roles(sites: Sites) -> None:
    boss = staff(sites, SCOPE_READ, CONTACT)
    who = admin_principal(get(boss))
    assert who is not None
    assert (who.sub, who.user_id, who.via, who.tenant_id) == (
        str(boss.pk),
        str(boss.pk),
        "web",
        sites.hanbit.pk,
    )
    assert {SCOPE_READ, CONTACT} <= set(who.scopes) and SCOPE_HANDLE not in who.scopes
    stranger = User.objects.create(username="stranger", is_staff=True, is_superuser=True)
    with pytest.raises(TenantForbidden):  # 이 테넌트의 멤버십이 없다
        model_admin().changelist_view(get(stranger))
    assert logs("view") == []


# --- 처리 액션 ---


def test_actions_call_the_service_and_log_update_lines_per_row(sites: Sites) -> None:
    one, two, shut = make(sites, 3)
    close(principal(sites.hanbit, SCOPE_HANDLE, sub="kim"), shut.pk)
    boss = staff(sites, SCOPE_READ, SCOPE_HANDLE)
    ma = model_admin()
    request = post(boss)
    ma.answer_selected(request, Inquiry.objects.filter(pk__in=[one.pk, shut.pk]))
    states = dict(Inquiry.objects.values_list("pk", "status"))
    assert (states[one.pk], states[two.pk], states[shut.pk]) == ("answered", "open", "closed")
    ma.close_selected(request, Inquiry.objects.filter(pk=two.pk))
    assert Inquiry.objects.get(pk=two.pk).status == "closed"
    lines = [(line.target_id, line.detail, line.user_id) for line in logs("update")]
    assert lines[-2:] == [
        (one.pk, {"edge": "answer"}, str(boss.pk)),
        (two.pk, {"edge": "close"}, str(boss.pk)),
    ]
    sent = sorted(str(m) for m in request._messages)  # type: ignore[attr-defined]
    assert len(sent) == 3 and "1건은" in "".join(sent)  # 이미 닫힌 한 건은 처리 못 했다고 알린다
    actions = {
        a.action for a in AuditEvent.objects.filter(kind=AuditEvent.Kind.CHANGE, target_id=one.pk)
    }
    assert "inquiry.answered" in actions
    no_plain([line[1] for line in lines], list(AuditEvent.objects.values("meta", "changes")))


def test_action_through_the_changelist_post_reaches_the_service(sites: Sites) -> None:
    one, two = make(sites, 2)
    boss = staff(sites, SCOPE_READ, SCOPE_HANDLE)
    request = post(boss, action="answer_selected", _selected_action=[one.pk], index="0")
    response = model_admin().changelist_view(request)
    assert response.status_code == 302
    states = dict(Inquiry.objects.values_list("pk", "status"))
    assert (states[one.pk], states[two.pk]) == ("answered", "open")
    assert logs("view") == []  # 처리 되돌림에는 목록 조회 줄이 없다


def test_actions_need_the_handle_scope_and_leave_no_trace(sites: Sites) -> None:
    (created,) = make(sites)
    reader = staff(sites, SCOPE_READ, CONTACT)
    ma = model_admin()
    assert set(ma.get_actions(get(reader))) == set()  # 처리 스코프가 없으면 액션이 없다
    for action in (ma.answer_selected, ma.close_selected):
        with pytest.raises(NotPermitted):
            action(post(reader), Inquiry.objects.filter(pk=created.pk))
    assert Inquiry.objects.get(pk=created.pk).status == "open"
    assert logs("update") == []


# --- 사슬 ---


def test_the_admin_lines_keep_the_access_chain_intact(sites: Sites) -> None:
    (created,) = make(sites)
    boss = staff(sites, SCOPE_READ, SCOPE_HANDLE, CONTACT)
    listed(boss)
    model_admin().changeform_view(get(boss), created.pk)
    model_admin().answer_selected(post(boss), Inquiry.objects.filter(pk=created.pk))
    count, broken = access.verify()
    assert (count, broken) == (3, None)
