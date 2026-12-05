"""데모 앱의 API 문서(`/api/docs`·`openapi.json`)에 키트 길이 응답·오류 Schema 와 함께 뜬다."""

from django.test import Client


def test_the_docs_page_and_the_schema_show_the_kit_routes() -> None:
    client = Client()
    assert client.get("/api/docs").status_code == 200

    paths = client.get("/api/openapi.json").json()["paths"]
    responses = paths["/kit/audit/{target_type}/{target_id}/"]["get"]["responses"]
    schemas = {
        status: found["content"]["application/json"]["schema"]["$ref"].rsplit("/", 1)[1]
        for status, found in responses.items()
    }
    assert schemas == {
        "200": "KitAuditTimeline",
        "401": "KitErrorBody",
        "403": "KitErrorBody",
        "404": "KitErrorBody",
    }
