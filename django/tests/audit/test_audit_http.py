"""audit Router 의 응답 Schema 가 서비스 모양과 같다. DB 없음(HTTP 동작은 example/tests)."""

from sandcorp_kit.audit.history import TimelineItem
from sandcorp_kit.audit.http import KitAuditTimelineItem


def test_the_response_schema_has_every_timeline_key_and_no_other() -> None:
    fields = KitAuditTimelineItem.model_fields
    assert set(fields) == set(TimelineItem.__annotations__)
    assert all(field.is_required() for field in fields.values())
