"""데모 시나리오 — 수강생 첨부 파일(저장소 모듈 M11).

원장이 서명된 PUT 으로 올리고(임시 키) `complete` 로 검증한 뒤 붙인다. 강사·열람자는 올리지도
붙이지도 못하고, 다른 학원은 파일도 수강생도 없는 것처럼 본다. 입구마다 성공·거부를 본다:
올리기 시작·완료·붙이기·목록·내려받기·지우기·서명 주소.
"""

import hashlib
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import timedelta
from typing import TYPE_CHECKING

import pytest
from booking.attachments import PURPOSE
from booking.models import Student, StudentAttachment
from django.conf import settings as django_settings
from django.core.exceptions import ValidationError
from django.test import Client, override_settings

from sandcorp_kit.core.clock import now
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.ext.testing import for_this_test
from sandcorp_kit.core.models import Membership, Tenant
from sandcorp_kit.perm.models import Role
from sandcorp_kit.storage.fake import FakeStorage
from sandcorp_kit.storage.models import StoredFile
from sandcorp_kit.storage.policy import PURPOSES, Purpose
from tests.people import login, member
from tests.shared_rows import shared_fixture

if TYPE_CHECKING:
    from django.test.client import _MonkeyPatchedWSGIResponse as Response

pytestmark = pytest.mark.django_db

HANBIT = {"X-Tenant": "hanbit"}
DASOM = {"X-Tenant": "dasom"}
PDF = b"%PDF-1.4\n" + b"demo attachment " * 20
PNG_LIE = b"this is plain text, not a png"


@dataclass
class World:
    hanbit: Tenant
    dasom: Tenant
    director: Client
    teacher: Client
    viewer: Client
    other_director: Client
    student: Student
    other_student: Student


@dataclass
class Rows:
    """모듈에서 한 번 만드는 DB 행(`shared_rows.py`) — 로그인한 `Client` 는 시험마다 만든다."""

    hanbit: Tenant
    dasom: Tenant
    director: Membership
    teacher: Membership
    viewer: Membership
    other_director: Membership
    student: Student
    other_student: Student


def _build_world() -> Rows:
    hanbit = Tenant.objects.create(slug="hanbit", name="한빛")
    dasom = Tenant.objects.create(slug="dasom", name="다솜")
    Role.objects.create(
        tenant=hanbit, key="uploader", name="업로더", scopes=["booking.read", "student.update"]
    )
    director = member(hanbit, "director", "admin")
    # 수강생 쓰기는 있고 연락처 열람(student.read_contact)은 없다 — 올리기만 되고 목록은 안 된다.
    teacher = member(hanbit, "teacher", "uploader")
    viewer = member(hanbit, "viewer", "viewer")
    other_director = member(dasom, "other", "admin")
    with with_tenant(hanbit):
        student = Student.objects.create(name="가상 학생 1", phone="010-0000-0001")
    with with_tenant(dasom):
        other_student = Student.objects.create(name="다른 학원 학생", phone="010-0000-0002")
    return Rows(hanbit, dasom, director, teacher, viewer, other_director, student, other_student)


@contextmanager
def _enter_world(rows: Rows) -> Iterator[World]:
    yield World(
        rows.hanbit,
        rows.dasom,
        login(rows.director),
        login(rows.teacher),
        login(rows.viewer),
        login(rows.other_director),
        rows.student,
        rows.other_student,
    )


world = shared_fixture(_build_world, _enter_world, name="world")


def _begin(
    client: Client,
    data: bytes = PDF,
    *,
    purpose: str = PURPOSE,
    content_type: str = "application/pdf",
    headers: dict[str, str] | None = None,
) -> "Response":
    return client.post(
        "/kit/storage/uploads",
        data={
            "purpose": purpose,
            "name": "동의서.pdf",
            "size": len(data),
            "content_type": content_type,
            "sha256": hashlib.sha256(data).hexdigest(),
        },
        content_type="application/json",
        headers=headers or HANBIT,
    )


def _upload(client: Client, data: bytes = PDF, *, complete: bool = True) -> str:
    """올리기 시작 → 서명된 PUT → (선택) complete. 파일 id."""
    begin = _begin(client, data)
    assert begin.status_code == 201, begin.content
    body = begin.json()
    assert "key" not in body["file"]
    assert "incoming_key" not in body["file"]
    put = client.put(body["upload"]["url"], data=data, content_type="application/pdf")
    assert put.status_code == 200
    file_id: str = body["file"]["id"]
    if complete:
        done = client.post(f"/kit/storage/files/{file_id}/complete", headers=HANBIT)
        assert done.status_code == 200, done.content
        assert done.json()["status"] == "ready"
    return file_id


def _attach(client: Client, student: Student, file_id: str, headers: dict[str, str]) -> "Response":
    return client.post(
        f"/api/students/{student.pk}/attachments",
        data={"file": file_id},
        content_type="application/json",
        headers=headers,
    )


def test_upload_attach_list_download_delete(world: World) -> None:
    file_id = _upload(world.director)
    created = _attach(world.director, world.student, file_id, HANBIT)
    assert created.status_code == 201
    item = created.json()
    assert (item["file"], item["name"], item["size"]) == (file_id, "동의서.pdf", len(PDF))
    assert "key" not in item

    listing = world.director.get(f"/api/students/{world.student.pk}/attachments", headers=HANBIT)
    assert [row["id"] for row in listing.json()["items"]] == [item["id"]]

    url = world.director.get(
        f"/api/students/{world.student.pk}/attachments/{item['id']}", headers=HANBIT
    ).json()["url"]
    got = Client().get(url)  # 서명 주소 — 세션 없이 서명만 본다
    assert got.status_code == 200
    assert b"".join(got.streaming_content) == PDF  # type: ignore[attr-defined]
    assert got["Content-Disposition"].startswith("attachment;")
    assert got["X-Content-Type-Options"] == "nosniff"

    gone = world.director.delete(
        f"/api/students/{world.student.pk}/attachments/{item['id']}", headers=HANBIT
    )
    assert gone.status_code == 204
    with with_tenant(world.hanbit):
        assert StoredFile.objects.get(pk=file_id).status == StoredFile.Status.DELETED
        assert not StudentAttachment.objects.exists()
    assert Client().get(url).status_code == 404  # 객체도 지웠다
    after = world.director.get(f"/api/students/{world.student.pk}/attachments", headers=HANBIT)
    assert after.json()["items"] == []


def test_failed_byte_delete_keeps_the_attachment_removable(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """바이트 삭제가 실패하면 연결·파일 모두 그대로라 다시 지울 수 있다."""
    file_id = _upload(world.director)
    item = _attach(world.director, world.student, file_id, HANBIT).json()
    path = f"/api/students/{world.student.pk}/attachments/{item['id']}"
    real = FakeStorage.delete

    def outage(self: FakeStorage, key: str) -> None:
        raise OSError("temporary storage outage")

    monkeypatch.setattr(FakeStorage, "delete", outage)
    with pytest.raises(OSError, match="outage"):
        world.director.delete(path, headers=HANBIT)
    monkeypatch.setattr(FakeStorage, "delete", real)
    with with_tenant(world.hanbit):
        assert StoredFile.objects.get(pk=file_id).status == StoredFile.Status.READY
        assert StudentAttachment.objects.filter(pk=item["id"]).exists()
    assert world.director.delete(path, headers=HANBIT).status_code == 204
    with with_tenant(world.hanbit):
        assert StoredFile.objects.get(pk=file_id).status == StoredFile.Status.DELETED


def test_each_entrance_refuses_users_without_the_scope(world: World) -> None:
    file_id = _upload(world.director)
    attached = _attach(world.director, world.student, file_id, HANBIT).json()
    path = f"/api/students/{world.student.pk}/attachments"

    # 올리기 시작 — 열람자는 student.update 가 없다.
    assert _begin(world.viewer).status_code == 403
    # 완료 — 올린 파일을 남이 완료할 수 없다.
    pending = _begin(world.director).json()["file"]["id"]
    assert (
        world.viewer.post(f"/kit/storage/files/{pending}/complete", headers=HANBIT).status_code
        == 403
    )
    # 붙이기·목록·내려받기·지우기.
    assert _attach(world.viewer, world.student, file_id, HANBIT).status_code == 403
    assert world.viewer.get(path, headers=HANBIT).status_code == 403
    assert world.viewer.get(f"{path}/{attached['id']}", headers=HANBIT).status_code == 403
    assert world.viewer.delete(f"{path}/{attached['id']}", headers=HANBIT).status_code == 403
    # 저장소 입구: 조회·내려받기 주소는 연락처 열람이 없으면, 지우기는 쓰기 권한이 없으면 거부.
    assert world.teacher.get(f"/kit/storage/files/{file_id}", headers=HANBIT).status_code == 403
    assert (
        world.teacher.get(f"/kit/storage/files/{file_id}/download", headers=HANBIT).status_code
        == 403
    )
    assert world.teacher.get(path, headers=HANBIT).status_code == 403
    assert world.viewer.delete(f"/kit/storage/files/{file_id}", headers=HANBIT).status_code == 403
    # 거부된 시도는 아무것도 바꾸지 않았다.
    with with_tenant(world.hanbit):
        assert StudentAttachment.objects.count() == 1
        assert StoredFile.objects.get(pk=file_id).status == StoredFile.Status.READY
    # 쓰기 권한만 있는 역할(강사 uploader)은 올리고 붙일 수 있다.
    assert _begin(world.teacher).status_code == 201


def test_other_academy_sees_nothing(world: World) -> None:
    file_id = _upload(world.director)
    attached = _attach(world.director, world.student, file_id, HANBIT).json()
    path = f"/api/students/{world.student.pk}/attachments"
    # 같은 id 라도 다른 학원 문맥에서는 없는 것이다.
    assert world.other_director.get(path, headers=DASOM).status_code == 404
    assert world.other_director.get(f"{path}/{attached['id']}", headers=DASOM).status_code == 404
    assert world.other_director.delete(f"{path}/{attached['id']}", headers=DASOM).status_code == 404
    assert _attach(world.other_director, world.student, file_id, DASOM).status_code == 404
    # 다른 학원의 파일을 우리 수강생에게 붙일 수 없다.
    other_file = _upload_in(world.other_director, DASOM)
    assert _attach(world.director, world.student, other_file, HANBIT).status_code == 404
    # 파일 입구도 같다.
    for suffix in ("", "/download"):
        got = world.other_director.get(f"/kit/storage/files/{file_id}{suffix}", headers=DASOM)
        assert got.status_code == 404
    assert (
        world.other_director.post(
            f"/kit/storage/files/{file_id}/complete", headers=DASOM
        ).status_code
        == 404
    )
    assert (
        world.other_director.delete(f"/kit/storage/files/{file_id}", headers=DASOM).status_code
        == 404
    )
    # 내 학원의 수강생에게 내 학원의 파일을 붙이는 것은 된다.
    assert _attach(world.other_director, world.other_student, other_file, DASOM).status_code == 201


def test_public_base_url_gives_absolute_upload_and_download_urls(world: World) -> None:
    """저장소 기준 주소를 설정하면 HTTP 입구의 올리기·내려받기 주소가 절대 주소다(봇 클라이언트)."""
    base = "https://example.test"
    kit = {**django_settings.SANDCORP_KIT, "STORAGE": {"PUBLIC_BASE_URL": base}}
    with override_settings(SANDCORP_KIT=kit):
        begin = _begin(world.director).json()
        assert begin["upload"]["url"].startswith(f"{base}/kit/storage/o/")
        file_id = _upload(world.director)
        item = _attach(world.director, world.student, file_id, HANBIT).json()
        for path in (
            f"/api/students/{world.student.pk}/attachments/{item['id']}",
            f"/kit/storage/files/{file_id}/download",
        ):
            url = world.director.get(path, headers=HANBIT).json()["url"]
            assert url.startswith(f"{base}/kit/storage/o/")
            got = Client().get(url)
            assert b"".join(got.streaming_content) == PDF  # type: ignore[attr-defined]


def _upload_in(client: Client, headers: dict[str, str]) -> str:
    begin = _begin(client, headers=headers).json()
    client.put(begin["upload"]["url"], data=PDF, content_type="application/pdf")
    file_id: str = begin["file"]["id"]
    assert client.post(f"/kit/storage/files/{file_id}/complete", headers=headers).status_code == 200
    return file_id


def test_only_ready_files_of_the_purpose_can_be_attached(world: World) -> None:
    pending = _upload(world.director, complete=False)
    refused = _attach(world.director, world.student, pending, HANBIT)
    assert refused.status_code == 400
    assert refused.json()["error"] == "upload_rejected"
    assert refused.json()["fields"] == {"file": ["invalid_file"]}

    other = Purpose(
        "other_docs",
        max_size=1024,
        content_types=frozenset({"application/pdf"}),
        write_scope="student.update",
        read_scope="student.read_contact",
    )
    for_this_test(PURPOSES.override({"other_docs": other}))
    begin = _begin(world.director, purpose="other_docs").json()
    world.director.put(begin["upload"]["url"], data=PDF, content_type="application/pdf")
    wrong = begin["file"]["id"]
    world.director.post(f"/kit/storage/files/{wrong}/complete", headers=HANBIT)
    refused = _attach(world.director, world.student, wrong, HANBIT)
    assert refused.status_code == 400
    assert refused.json()["fields"] == {"file": ["invalid_file"]}
    unknown = _attach(world.director, world.student, "NOPE", HANBIT)
    assert unknown.status_code == 404
    with with_tenant(world.hanbit):
        assert not StudentAttachment.objects.exists()


def test_a_file_attaches_only_once(world: World) -> None:
    file_id = _upload(world.director)
    assert _attach(world.director, world.student, file_id, HANBIT).status_code == 201
    again = _attach(world.director, world.student, file_id, HANBIT)
    assert again.status_code == 409
    with with_tenant(world.hanbit):
        second = Student.objects.create(name="가상 학생 2", phone="010-0000-0003")
    assert _attach(world.director, second, file_id, HANBIT).status_code == 409


def test_content_that_does_not_match_the_declaration_never_becomes_ready(world: World) -> None:
    # 텍스트를 PNG 로 선언 — purpose 는 PNG 를 허용하므로 시작은 되지만 완료에서 거부된다.
    begin = _begin(world.director, PNG_LIE, content_type="image/png").json()
    world.director.put(begin["upload"]["url"], data=PNG_LIE, content_type="image/png")
    file_id = begin["file"]["id"]
    done = world.director.post(f"/kit/storage/files/{file_id}/complete", headers=HANBIT)
    assert done.status_code == 409
    assert done.json()["error"] == "upload_mismatch"
    assert done.json()["reason"] == "content_type"
    assert _attach(world.director, world.student, file_id, HANBIT).status_code == 400
    # 정책 밖(허용 안 된 형식·너무 큰 크기)은 시작부터 거부.
    assert _begin(world.director, content_type="text/plain").status_code == 400
    big = _begin(world.director, PDF + b"x" * (5 * 1024 * 1024))
    assert big.status_code == 400
    assert big.json()["fields"]["size"] == ["too_large"]


def test_signed_put_url_is_tied_to_the_incoming_key_and_signature(world: World) -> None:
    begin = _begin(world.director).json()
    url = begin["upload"]["url"]
    assert "/_incoming/" in url
    assert Client().put(url + "x", data=PDF, content_type="application/pdf").status_code == 403
    assert Client().put(url, data=PDF + b"!", content_type="application/pdf").status_code == 403
    assert Client().put(url, data=PDF, content_type="image/png").status_code == 403
    assert Client().get(url).status_code == 403  # 메서드가 다르다


def test_kit_file_field_validates_status_and_purpose(world: World) -> None:
    file_id = _upload(world.director)
    pending = _upload(world.director, complete=False)
    with with_tenant(world.hanbit):
        row = StudentAttachment(student=world.student, file_id=file_id, created_at=now())
        row.full_clean(exclude=["tenant"])
        for bad in (pending, "NOPE"):
            row.file_id = bad
            with pytest.raises(ValidationError) as caught:
                row.full_clean(exclude=["tenant"])
            assert "file" in caught.value.message_dict
        StoredFile.objects.filter(pk=file_id).update(purpose="other")
        row.file_id = file_id
        with pytest.raises(ValidationError):
            row.full_clean(exclude=["tenant"])


def test_attachment_retention_is_recorded_on_ready(world: World) -> None:
    file_id = _upload(world.director)
    with with_tenant(world.hanbit):
        stored = StoredFile.objects.get(pk=file_id)
    assert stored.ready_at is not None
    assert stored.retain_until == stored.ready_at + timedelta(days=365 * 3)
