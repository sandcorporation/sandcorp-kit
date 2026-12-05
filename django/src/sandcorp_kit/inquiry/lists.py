"""관리 목록 정의 — 종류·상태·접수 기간(·파생 답장 상태)으로만 거른다(접수자로는 거르지 않는다).

이름·이메일·전화·연락처 원문·본문은 봉인한 열이라 출력(마스킹)에만 있고 검색·필터·정렬에는 없다
(쓰면 400 `invalid_filter`). 본문 검색 `q` 도 없다.

`reply_status`(답장 메일 발송 상태 — 연결 Message 의 상태에서 읽는 파생 칸)는 열이 아니라
`run` 이 각 행에 덧붙이고 `filter[reply_status]`·`filter[reply_status__in]` 으로 거른다."""

import re
from collections.abc import Mapping

from sandcorp_kit.core.errors import InvalidFilter, NotFound
from sandcorp_kit.core.listing import INVALID_QUERY_MESSAGE, GroupPage, ListPage, ListSpec
from sandcorp_kit.core.principal import Principal
from sandcorp_kit.inquiry import reply_status
from sandcorp_kit.inquiry.models import Inquiry

INQUIRIES = ListSpec(
    Inquiry,
    fields=[
        "kind",
        "status",
        "received_at",
        "answered_at",
        "closed_at",
        "handled_by",
        "submitter_sub",
        "name",
        "email",
        "phone",
        "contact",
        "body",
    ],
    filters={
        "kind": ["exact", "in"],
        "status": ["exact", "in"],
        "received_at": ["gte", "lte"],
    },
    sorts=["received_at", "kind", "status"],
    default_sort=["-received_at"],
)

_REPLY_FILTER = re.compile(r"^filter\[reply_status(__in)?\]$")


def run(principal: Principal, params: Mapping[str, str]) -> ListPage | GroupPage:
    """관리 목록 — `ListSpec` 에 파생 칸 `reply_status`(출력·필터)를 더한다."""
    rest: dict[str, str] = {}
    wanted: list[str] | None = None
    errors: dict[str, list[str]] = {}
    for name, value in params.items():
        match = _REPLY_FILTER.match(name)
        if match is None:
            rest[name] = value
            continue
        values = [v.strip() for v in value.split(",")] if match.group(1) else [value]
        if any(v not in reply_status.ALL for v in values):
            errors[name] = ["invalid_filter"]
        else:
            wanted = values if wanted is None else [v for v in wanted if v in values]
    if errors:
        raise InvalidFilter(INVALID_QUERY_MESSAGE, fields=errors)
    queryset = None if wanted is None else Inquiry.objects.filter(reply_status.condition(wanted))
    page = INQUIRIES.run(principal, rest, queryset)
    if "items" not in page:  # 집계(`group_by`)는 행이 없다
        return page
    items = page["items"]
    ids = [str(item["id"]) for item in items]
    linked = dict(Inquiry.objects.filter(pk__in=ids).values_list("pk", "reply_message_id"))
    state = reply_status.by_message(linked.values())
    for item in items:
        message_id = linked.get(str(item["id"]))
        item["reply_status"] = (
            reply_status.NONE if message_id is None else state.get(message_id, reply_status.NONE)
        )
    return page


def detail(principal: Principal, inquiry_id: str) -> dict[str, object]:
    """상세 한 건 — 목록과 같은 필드 공개·마스킹이고 접속기록 `view` 한 줄에 `target_id` 를 싣는다.

    없는 문의·다른 테넌트의 문의는 `NotFound`(문맥 테넌트의 기본 매니저로 찾는다)."""
    shown = INQUIRIES.output_fields(principal.scopes)
    found = Inquiry.objects.filter(pk=inquiry_id).values(*shown).first()
    if found is None:
        raise NotFound(f"문의 {inquiry_id} 이(가) 없다")
    item = INQUIRIES.present(principal, [dict(found)], shown, target_id=inquiry_id)[0]
    linked = (
        Inquiry.objects.filter(pk=inquiry_id).values_list("reply_message_id", flat=True).first()
    )
    state = reply_status.by_message([linked])
    item["reply_status"] = reply_status.NONE if linked is None else state.get(linked, "none")
    return item
