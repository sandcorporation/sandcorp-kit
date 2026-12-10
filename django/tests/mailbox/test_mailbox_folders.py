"""`list_folders` — 하위 폴더와 폴더 종류(spec/modules/mailbox.md 「공급자 API 감쌈」).

종류는 잘 알려진 폴더 이름으로 조회한 id 와 같을 때만 붙는다 — 표시 이름은 보지 않는다(다른 언어로
바꾼 이름으로 시험). 하위 폴더는 `childFolders` 를 끝까지, 깊이·개수 상한을 넘으면 `truncated`.
"""

from __future__ import annotations

import pytest

from sandcorp_kit.core.errors import FeatureUnavailable, NotPermitted, Transient
from sandcorp_kit.mailbox.provider import (
    FOLDER_COUNT_LIMIT,
    FOLDER_DEPTH_LIMIT,
    FOLDER_KINDS,
    Folder,
)
from sandcorp_kit.mailbox.service import list_folders
from sandcorp_kit.mailbox.testing import ROOT_FOLDER_ID, FakeProviders
from tests.mailbox.conftest import INBOX, SENT, Mailbox, Sites
from tests.mailbox.flow import connect

pytestmark = pytest.mark.django_db

# 표시 이름이 한국어인 사서함 — 종류와 이름이 겹치지 않는다.
KO = {
    "inbox": "받은 편지함",
    "sentitems": "보낸 편지함",
    "drafts": "임시 보관함",
    "junkemail": "정크 메일",
    "deleteditems": "지운 편지함",
    "archive": "보관 처리됨",
}


def korean_mailbox(box: Mailbox) -> None:
    fakes = box.fakes
    fakes.folders.clear()
    for kind, name in KO.items():
        fakes.put_folder("adele", f"id-{kind}", name, kind=kind)
    fakes.put_folder("adele", "id-inquiry", "문의", parent="id-inbox")
    fakes.put_folder("adele", "id-faq", "자주 묻는 질문", parent="id-inquiry")
    fakes.put_folder("adele", "id-custom", "받은 편지함 2")  # 이름만 닮은 보통 폴더


def test_kinds_come_from_the_well_known_lookups_not_from_display_names(box: Mailbox) -> None:
    korean_mailbox(box)
    found = {folder.id: folder for folder in list_folders(box.line())}
    assert {folder.kind for folder in found.values() if folder.kind} == set(FOLDER_KINDS)
    assert {folder_id: found[folder_id].kind for folder_id in found} == {
        "id-inbox": "inbox",
        "id-sentitems": "sentitems",
        "id-drafts": "drafts",
        "id-junkemail": "junkemail",
        "id-deleteditems": "deleteditems",
        "id-archive": "archive",
        "id-inquiry": None,
        "id-faq": None,
        "id-custom": None,
    }


def test_a_folder_named_like_a_kind_is_not_that_kind(box: Mailbox) -> None:
    box.fakes.folders.clear()
    box.fakes.put_folder("adele", "id-real", "받은 편지함", kind="inbox")
    box.fakes.put_folder("adele", "id-fake", "Inbox")  # 영어 이름이어도 종류가 아니다
    box.fakes.put_folder("adele", "id-sent", "Inbox", kind="sentitems")  # 이름과 종류가 엇갈림
    kinds = {folder.id: folder.kind for folder in list_folders(box.line())}
    assert kinds == {"id-real": "inbox", "id-fake": None, "id-sent": "sentitems"}


def test_subfolders_of_the_inbox_are_listed_depth_first_with_parent_and_path(box: Mailbox) -> None:
    korean_mailbox(box)
    inquiry = next(folder for folder in list_folders(box.line()) if folder.id == "id-inquiry")
    assert inquiry == Folder(
        "id-inquiry", "문의", "id-inbox", ("받은 편지함", "문의"), None, truncated=False
    )
    order = [folder.id for folder in list_folders(box.line())]
    assert order.index("id-inbox") < order.index("id-inquiry") < order.index("id-faq")
    assert order.index("id-faq") + 1 == order.index("id-sentitems")  # 하위가 다 끝나야 다음 최상위
    faq = next(folder for folder in list_folders(box.line()) if folder.id == "id-faq")
    assert (faq.parent_id, faq.path) == ("id-inquiry", ("받은 편지함", "문의", "자주 묻는 질문"))
    top = next(folder for folder in list_folders(box.line()) if folder.id == "id-inbox")
    assert (top.parent_id, top.path) == (ROOT_FOLDER_ID, ("받은 편지함",))


def test_a_missing_kind_is_none_and_the_listing_still_works(box: Mailbox) -> None:
    """보관함 같은 종류의 폴더가 없으면 조회가 404 `ErrorItemNotFound` — 오류가 아니다."""
    found = list_folders(box.line())
    assert [(folder.id, folder.kind) for folder in found] == [(INBOX, "inbox"), (SENT, "sentitems")]
    lookups = [
        call.target.partition("?")[0]
        for call in box.fakes.calls
        if call.target.startswith("/v1.0/me/mailFolders/") and "/messages" not in call.target
    ]
    assert lookups[-len(FOLDER_KINDS) :] == [
        f"/v1.0/me/mailFolders/{kind}" for kind in FOLDER_KINDS
    ]


def test_the_call_count_is_six_lookups_plus_one_list_plus_one_per_folder_with_children(
    box: Mailbox,
) -> None:
    korean_mailbox(box)
    before = len(box.fakes.calls)
    list_folders(box.line())
    paths = [call.target.partition("?")[0] for call in box.fakes.calls[before:]]
    assert len([p for p in paths if p.split("/")[-1] in FOLDER_KINDS]) == 6
    assert paths.count("/v1.0/me/mailFolders") == 1
    assert sorted(p for p in paths if p.endswith("/childFolders")) == [
        "/v1.0/me/mailFolders/id-inbox/childFolders",
        "/v1.0/me/mailFolders/id-inquiry/childFolders",
    ]
    assert len(paths) == 6 + 1 + 2


def test_child_pages_are_followed_to_the_end(box: Mailbox) -> None:
    box.fakes.page_size = 2
    for index in range(5):
        box.fakes.put_folder("adele", f"kid{index}", f"하위 {index}", parent=INBOX)
    found = list_folders(box.line())
    assert [folder.id for folder in found if folder.parent_id == INBOX] == [
        f"kid{index}" for index in range(5)
    ]
    child_calls = [call for call in box.fakes.calls if "/childFolders" in call.target]
    assert len(child_calls) == 3  # 2 + 2 + 1


def test_depth_beyond_the_limit_is_cut_and_marked_truncated(box: Mailbox) -> None:
    box.fakes.folders.clear()
    box.fakes.put_folder("adele", "d1", "단계 1", kind="inbox")
    for depth in range(2, FOLDER_DEPTH_LIMIT + 3):
        box.fakes.put_folder("adele", f"d{depth}", f"단계 {depth}", parent=f"d{depth - 1}")
    found = list_folders(box.line())
    assert [folder.id for folder in found] == [
        f"d{depth}" for depth in range(1, FOLDER_DEPTH_LIMIT + 1)
    ]
    last = found[-1]
    assert len(last.path) == FOLDER_DEPTH_LIMIT
    assert [folder.truncated for folder in found] == [False] * (FOLDER_DEPTH_LIMIT - 1) + [True]
    paths = [call.target for call in box.fakes.calls if call.target.endswith("/childFolders")]
    assert not any(f"/d{FOLDER_DEPTH_LIMIT}/" in target for target in paths)  # 더 내려가지 않았다


def test_count_at_the_limit_inside_one_parent_stops_the_page_and_marks_the_parent(
    box: Mailbox,
) -> None:
    box.fakes.folders.clear()
    box.fakes.put_folder("adele", "root-a", "가", kind="inbox")
    box.fakes.put_folder("adele", "root-b", "나")
    for index in range(FOLDER_COUNT_LIMIT):
        box.fakes.put_folder("adele", f"a{index}", f"가-{index}", parent="root-a")
    box.fakes.put_folder("adele", "b0", "나-0", parent="root-b")
    box.fakes.page_size = 300
    found = list_folders(box.line())
    assert len(found) == FOLDER_COUNT_LIMIT  # 한 개도 넘기지 않는다
    by_id = {folder.id: folder for folder in found}
    assert by_id["root-a"].truncated is True  # 하위를 다 담지 못했다
    assert "root-b" not in by_id and "b0" not in by_id
    assert not any(folder.truncated for folder in found if folder.id != "root-a")
    assert (
        sum("/childFolders" in call.target for call in box.fakes.calls) == 4
    )  # 300씩 넷째 쪽에서 멈춤


def test_a_top_level_longer_than_the_limit_stops_paging_and_marks_the_last_folder(
    box: Mailbox,
) -> None:
    box.fakes.folders.clear()
    for index in range(FOLDER_COUNT_LIMIT + 5):
        box.fakes.put_folder("adele", f"t{index:04d}", f"폴더-{index}")
    box.fakes.page_size = 400
    before = len(box.fakes.calls)
    found = list_folders(box.line())
    assert len(found) == FOLDER_COUNT_LIMIT
    assert [folder.truncated for folder in found].count(True) == 1
    assert found[-1].truncated is True
    top_pages = [
        c for c in box.fakes.calls[before:] if c.target.startswith("/v1.0/me/mailFolders?")
    ]
    assert len(top_pages) == 3  # 400·400·400 — 1000 개째 다음 쪽(넷째)은 읽지 않는다


def test_exactly_the_limit_is_complete_and_not_marked(box: Mailbox) -> None:
    box.fakes.folders.clear()
    for index in range(FOLDER_COUNT_LIMIT):
        box.fakes.put_folder("adele", f"t{index:04d}", f"폴더-{index}")
    box.fakes.page_size = 500
    found = list_folders(box.line())
    assert len(found) == FOLDER_COUNT_LIMIT
    assert not any(folder.truncated for folder in found)


def test_a_repeated_next_link_stops_the_listing_and_marks_the_last_folder(box: Mailbox) -> None:
    box.fakes.folders.clear()
    for index in range(6):
        box.fakes.put_folder("adele", f"t{index}", f"폴더-{index}")
    box.fakes.page_size = 2
    box.fakes.tamper["folder_loop"] = True  # 어느 쪽에서나 같은 다음 주소
    found = list_folders(box.line())
    assert [folder.id for folder in found] == ["t0", "t1", "t0", "t1"]  # 두 쪽에서 멈춘다
    assert [folder.truncated for folder in found] == [False, False, False, True]


def test_a_failed_lookup_other_than_not_found_stops_the_listing(box: Mailbox) -> None:
    box.fakes.tamper["read_status"] = 429
    with pytest.raises(Transient):
        list_folders(box.line())
    box.fakes.tamper.update(read_status=403, graph_code="ErrorAccessDenied")
    with pytest.raises(NotPermitted):
        list_folders(box.line())


def test_a_gmail_line_has_no_folders(sites: Sites, fakes: FakeProviders) -> None:
    from sandcorp_kit.core.context import with_tenant
    from sandcorp_kit.mailbox.models import MailConnection

    connect(sites.staff("mailbox.manage"), fakes, "gina", provider="google")
    calls = len(fakes.calls)
    with with_tenant(sites.hanbit), pytest.raises(FeatureUnavailable) as caught:
        list_folders(MailConnection.objects.get())
    assert caught.value.code == "mailbox_no_read"
    assert len(fakes.calls) == calls
