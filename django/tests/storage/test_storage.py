"""파일 저장소(M11) — 서비스·서명 주소 끝점·관리 명령·fake/local 어댑터.

design.md M11 「시험 기준」: 서명 PUT·GET / 만료 주소 거부 / 다른 테넌트 키 서명 거부 / 크기·해시
불일치 시 ready 안 됨 / `complete` 뒤 살아 있는 PUT 주소로 다시 올려도 ready 파일 그대로 / 읽기
도중 임시 객체를 바꿔도 불변 키 해시 = 기록된 sha256 / SERVER_COPY 에서 검증 뒤 덮어쓰기 →
ready 안 됨 / 불변 키로 PUT 서명 요청 거부. S3 실연동(MinIO)은 `test_storage_s3.py`(Stubber).
"""

from __future__ import annotations

import hashlib
import io
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from django.core.handlers.wsgi import WSGIRequest
from django.core.management import call_command
from django.db import models
from django.test import Client, override_settings

from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.errors import InsufficientScope, KitConfigError, NotFound, NotPermitted
from sandcorp_kit.core.ext.adapter import AccountRef, make
from sandcorp_kit.core.ext.errors import RecordedAccountMissing
from sandcorp_kit.core.ext.testing import for_this_test
from sandcorp_kit.core.models import Membership, Tenant
from sandcorp_kit.core.principal import SESSION_ISSUER, Principal
from sandcorp_kit.perm.effective import membership_scopes
from sandcorp_kit.storage import checks, service, slots
from sandcorp_kit.storage.backends import CHUNK, ObjectMissing
from sandcorp_kit.storage.errors import UploadMismatch, UploadRejected
from sandcorp_kit.storage.fake import FakeStorage
from sandcorp_kit.storage.fields import KitFileField, attach
from sandcorp_kit.storage.local import LocalStorage
from sandcorp_kit.storage.models import StoredFile
from sandcorp_kit.storage.policy import PURPOSES, Purpose
from tests.people import login, member
from tests.shared_rows import shared_fixture

if TYPE_CHECKING:
    from django.test.client import _MonkeyPatchedWSGIResponse as Response

pytestmark = pytest.mark.django_db

DOCS = Purpose(
    "docs",
    max_size=1024,
    content_types=frozenset({"text/plain", "image/png", "application/pdf"}),
    write_scope="booking.update",
    read_scope="booking.read",
    retain=timedelta(days=30),
)
BYTES = b"hello storage " * 10
SHA = hashlib.sha256(BYTES).hexdigest()
HANBIT = {"X-Tenant": "hanbit"}
JSON: dict[str, Any] = {"content_type": "application/json", "headers": HANBIT}


@dataclass
class World:
    hanbit: Tenant
    dasom: Tenant
    director: Membership
    viewer: Membership
    fake: FakeStorage


def _build_world() -> World:
    hanbit = Tenant.objects.create(slug="hanbit", name="한빛")
    dasom = Tenant.objects.create(slug="dasom", name="다솜")
    director = member(hanbit, "director", "admin")
    viewer = member(hanbit, "viewer", "viewer")
    return World(hanbit, dasom, director, viewer, FakeStorage())


@contextmanager
def _enter_world(world: World) -> Iterator[World]:
    world.fake = FakeStorage()
    for_this_test(PURPOSES.override({"docs": DOCS}))
    for_this_test(slots.backend.override(world.fake))
    yield world


world = shared_fixture(_build_world, _enter_world, name="world")


def web(m: Membership) -> Principal:
    return Principal(
        iss=SESSION_ISSUER,
        sub=str(m.user_id),
        kind="user",
        via="web",
        user_id=str(m.user_id),
        tenant_id=m.tenant_id,
        membership_id=m.pk,
        scopes=membership_scopes(m.pk),
    )


def _begin(w: World, data: bytes = BYTES, **kwargs: object) -> service.Upload:
    values: dict[str, object] = {
        "name": "a.txt",
        "size": len(data),
        "content_type": "text/plain",
        "sha256": hashlib.sha256(data).hexdigest(),
    } | kwargs
    with with_tenant(w.hanbit):
        return service.begin_upload(web(w.director), "docs", **values)  # type: ignore[arg-type]


def _put(url: str, data: bytes, content_type: str = "text/plain") -> Response:
    return Client().put(url, data=data, content_type=content_type)


def _complete(w: World, file_id: str) -> StoredFile:
    with with_tenant(w.hanbit):
        return service.complete(web(w.director), file_id)


# --- 서비스: 올리기 → ready → 내려받기 ---


def test_signed_put_complete_and_signed_get(world: World) -> None:
    upload = _begin(world)
    assert upload.file.status == "pending"
    assert upload.file.incoming_key.startswith(f"{world.hanbit.pk}/_incoming/")
    assert _put(upload.url, BYTES).status_code == 200
    stored = _complete(world, upload.file.pk)
    assert stored.status == "ready"
    assert stored.retain_until is not None
    assert world.fake.read(stored.key) == BYTES
    assert world.fake.read(stored.incoming_key) is None  # 임시 객체는 지운다
    with with_tenant(world.hanbit):
        url = service.download_url(web(world.viewer), stored.pk)
    got = Client().get(url)
    assert got.status_code == 200
    assert b"".join(got.streaming_content) == BYTES  # type: ignore[attr-defined]
    assert got["Content-Disposition"].startswith("attachment")
    assert got["X-Content-Type-Options"] == "nosniff"


def test_complete_is_idempotent(world: World) -> None:
    upload = _begin(world)
    _put(upload.url, BYTES)
    first = _complete(world, upload.file.pk)
    assert _complete(world, upload.file.pk).ready_at == first.ready_at


def test_ready_and_deleted_events(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[tuple[str, object]] = []
    original = service.emit  # type: ignore[attr-defined]

    def spy(name: str, **kwargs: object) -> object:
        seen.append((name, kwargs["payload"]))
        return original(name, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(service, "emit", spy)  # 사건 이름·페이로드 기록
    upload = _begin(world)
    _put(upload.url, BYTES)
    stored = _complete(world, upload.file.pk)
    with with_tenant(world.hanbit):
        service.delete_file(web(world.director), stored.pk)
    payload = {"file": stored.pk, "purpose": "docs"}
    assert seen == [("storage.file.ready", payload), ("storage.file.deleted", payload)]
    assert world.fake.read(stored.key) is None
    with with_tenant(world.hanbit), pytest.raises(NotFound):
        service.get_file(web(world.director), stored.pk)


# --- 서명 주소 거부 ---


def test_expired_and_tampered_urls_rejected(world: World) -> None:
    clock = FixedClock()
    with use_clock(clock):
        upload = _begin(world)
        clock.advance(301)
        late = _put(upload.url, BYTES)
    assert (late.status_code, late.json()["error"]) == (403, "bad_signature")
    fresh = _begin(world)
    tampered = fresh.url.replace("&s=", "&s=0")
    assert _put(tampered, BYTES).status_code == 403
    other_key = fresh.url.replace(fresh.file.incoming_key, fresh.file.key)
    assert _put(other_key, BYTES).status_code == 403
    assert Client().get(fresh.url).status_code == 403  # PUT 서명으로 GET 못 함
    wrong_type = _put(fresh.url, BYTES, content_type="text/html")
    assert wrong_type.status_code == 403
    assert _put(fresh.url, BYTES + b"x").status_code == 403  # 길이가 서명과 다름
    assert world.fake.read(fresh.file.incoming_key) is None
    body = late.content.decode()
    assert "s=" not in body and fresh.url not in body  # 서명·주소를 오류 본문에 싣지 않음


def test_other_tenant_key_and_put_to_immutable_key_refused(world: World) -> None:
    upload = _begin(world)
    with with_tenant(world.hanbit):
        with pytest.raises(NotPermitted):
            service.sign(world.fake, f"{world.dasom.pk}/_incoming/X", "PUT")
        with pytest.raises(NotPermitted):
            service.sign(world.fake, f"{world.dasom.pk}/docs/X", "GET")
        with pytest.raises(NotPermitted):
            service.sign(world.fake, upload.file.key, "PUT")


def test_other_tenant_cannot_see_file(world: World) -> None:
    upload = _begin(world)
    _put(upload.url, BYTES)
    stored = _complete(world, upload.file.pk)
    outsider = member(world.dasom, "outsider", "admin")
    with with_tenant(world.dasom):
        with pytest.raises(NotFound):
            service.get_file(web(outsider), stored.pk)
        with pytest.raises(NotFound):
            service.download_url(web(outsider), stored.pk)


# --- 검증 ---


@pytest.mark.parametrize(
    ("sent", "reason"),
    [
        (BYTES[:-1], "size"),
        (BYTES[:-1] + b"X", "sha256"),
    ],
)
def test_mismatch_never_ready(world: World, sent: bytes, reason: str) -> None:
    upload = _begin(world)
    world.fake.write(upload.file.incoming_key, sent)
    with pytest.raises(UploadMismatch) as caught:
        _complete(world, upload.file.pk)
    assert caught.value.extra["reason"] == reason
    upload.file.refresh_from_db()
    assert upload.file.status == "pending"
    assert world.fake.read(upload.file.key) is None


def test_missing_upload_and_content_sniff(world: World) -> None:
    upload = _begin(world)
    with pytest.raises(UploadMismatch) as caught:
        _complete(world, upload.file.pk)
    assert caught.value.extra["reason"] == "missing"
    png = _begin(world, content_type="image/png")  # 텍스트를 PNG 로 선언
    world.fake.write(png.file.incoming_key, BYTES)
    with pytest.raises(UploadMismatch) as caught:
        _complete(world, png.file.pk)
    assert caught.value.extra["reason"] == "content_type"


def test_live_put_url_after_complete_cannot_change_ready_file(world: World) -> None:
    upload = _begin(world)
    _put(upload.url, BYTES)
    stored = _complete(world, upload.file.pk)
    evil = b"E" * len(BYTES)
    assert _put(upload.url, evil).status_code == 200  # 아직 살아 있는 주소 — 임시 키에만 쓴다
    assert world.fake.read(stored.key) == BYTES
    assert _complete(world, stored.pk).sha256 == SHA


def test_overwrite_during_read_keeps_verified_bytes(world: World) -> None:
    """경합 — 첫 청크를 읽은 뒤 임시 객체를 다른 바이트로 바꿔도 불변 키 바이트의 해시 = sha256."""
    racing = FakeStorage(chunk=8)
    upload = _begin(world)
    racing.write(upload.file.incoming_key, BYTES, "text/plain")

    def swap(key: str, n: int) -> None:
        if n == 1:
            racing.write(key, b"Z" * len(BYTES))

    racing.on_chunk = swap
    with slots.backend.override(racing):
        stored = _complete(world, upload.file.pk)
    data = racing.read(stored.key)
    assert data is not None
    assert hashlib.sha256(data).hexdigest() == stored.sha256 == SHA


def test_server_copy_refuses_overwrite_after_verify(world: World) -> None:
    upload = _begin(world)
    world.fake.write(upload.file.incoming_key, BYTES)

    def overwrite(src: str, dst: str) -> None:
        world.fake.write(src, b"Z" * len(BYTES))

    world.fake.on_copy = overwrite
    with (
        override_settings(SANDCORP_KIT={**_kit(), "STORAGE": {"SERVER_COPY": True}}),
        slots.backend.override(world.fake),  # 설정이 바뀌면 슬롯이 다시 묶인다
        pytest.raises(UploadMismatch) as caught,
    ):
        _complete(world, upload.file.pk)
    assert caught.value.extra["reason"] == "changed"
    upload.file.refresh_from_db()
    assert upload.file.status == "pending"
    assert world.fake.read(upload.file.key) is None


def test_server_copy_happy_path(world: World) -> None:
    upload = _begin(world)
    world.fake.write(upload.file.incoming_key, BYTES)
    with (
        override_settings(SANDCORP_KIT={**_kit(), "STORAGE": {"SERVER_COPY": True}}),
        slots.backend.override(world.fake),
    ):
        stored = _complete(world, upload.file.pk)
    assert stored.status == "ready"
    assert world.fake.read(stored.key) == BYTES


def _kit() -> dict[str, object]:
    from django.conf import settings

    return dict(settings.SANDCORP_KIT)


# --- 정책·권한 ---


@pytest.mark.parametrize(
    ("kwargs", "field"),
    [
        ({"size": 2048}, "size"),
        ({"size": 0}, "size"),
        ({"content_type": "text/html"}, "content_type"),
        ({"sha256": "zz"}, "sha256"),
        ({"name": "../a"}, "name"),
    ],
)
def test_policy_rejects(world: World, kwargs: dict[str, object], field: str) -> None:
    with pytest.raises(UploadRejected) as caught:
        _begin(world, BYTES, **kwargs)
    assert field in caught.value.fields
    with with_tenant(world.hanbit):
        assert not StoredFile.objects.exists()


def test_scope_required(world: World) -> None:
    with with_tenant(world.hanbit):
        with pytest.raises(UploadRejected):
            service.begin_upload(
                web(world.director), "nope", name="a", size=1, content_type="text/plain", sha256=SHA
            )
        with pytest.raises(InsufficientScope):
            service.begin_upload(
                web(world.viewer), "docs", name="a", size=1, content_type="text/plain", sha256=SHA
            )
    upload = _begin(world)
    with with_tenant(world.hanbit), pytest.raises(InsufficientScope):
        service.complete(web(world.viewer), upload.file.pk)


# --- HTTP ---


def test_http_flow_and_refusals(world: World) -> None:
    director = login(world.director)
    viewer = login(world.viewer)
    body = {"purpose": "docs", "name": "a.txt", "size": len(BYTES)}
    body |= {"content_type": "text/plain", "sha256": SHA}
    begun = director.post("/kit/storage/uploads", body, **JSON)
    assert begun.status_code == 201, begun.content
    file_id = begun.json()["file"]["id"]
    assert "key" not in begun.json()["file"]
    up = begun.json()["upload"]
    assert _put(up["url"], BYTES, up["headers"]["Content-Type"]).status_code == 200
    done = director.post(f"/kit/storage/files/{file_id}/complete", headers=HANBIT)
    assert (done.status_code, done.json()["status"]) == (200, "ready")
    link = viewer.get(f"/kit/storage/files/{file_id}/download", headers=HANBIT)
    assert link.status_code == 200
    assert Client().get(link.json()["url"]).status_code == 200
    denied = viewer.post("/kit/storage/uploads", body, **JSON)
    assert (denied.status_code, denied.json()["error"]) == (403, "insufficient_scope")
    bad = director.post(
        "/kit/storage/uploads",
        body | {"size": 4096},
        content_type="application/json",
        headers=HANBIT,
    )
    assert (bad.status_code, bad.json()["error"]) == (400, "upload_rejected")
    assert viewer.delete(f"/kit/storage/files/{file_id}", headers=HANBIT).status_code == 403
    assert director.delete(f"/kit/storage/files/{file_id}", headers=HANBIT).status_code == 204
    assert viewer.get(f"/kit/storage/files/{file_id}", headers=HANBIT).status_code == 404
    outsider = login(member(world.dasom, "outsider", "admin"))
    assert (
        outsider.get(f"/kit/storage/files/{file_id}", headers={"X-Tenant": "dasom"}).status_code
        == 404
    )
    anonymous = Client().post("/kit/storage/uploads", body, **JSON)
    assert anonymous.status_code == 401


def test_http_mismatch_is_409(world: World) -> None:
    upload = _begin(world)
    world.fake.write(upload.file.incoming_key, b"x" * len(BYTES))
    got = login(world.director).post(
        f"/kit/storage/files/{upload.file.pk}/complete", headers=HANBIT
    )
    assert (got.status_code, got.json()["error"]) == (409, "upload_mismatch")
    assert got.json()["reason"] == "sha256"


def test_object_put_never_loads_the_whole_body(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    data = b"x" * (CHUNK + 10)
    with PURPOSES.override({"docs": replace(DOCS, max_size=len(data))}):
        upload = _begin(world, data)
    sizes: list[int] = []

    def put(backend: FakeStorage, key: str, stream: Iterable[bytes], content_type: str) -> None:
        sizes.extend(len(chunk) for chunk in stream)

    def whole(request: WSGIRequest) -> bytes:
        raise AssertionError("본문 전체를 읽었다")

    monkeypatch.setattr(FakeStorage, "put", put)
    monkeypatch.setattr(WSGIRequest, "body", property(whole))
    got = Client(enforce_csrf_checks=True).put(upload.url, data=data, content_type="text/plain")
    assert (got.status_code, sizes) == (200, [CHUNK, 10])


# --- 관리 명령 ---


def test_sweep_command_removes_stale_pending_only(world: World) -> None:
    clock = FixedClock()
    with use_clock(clock):
        stale = _begin(world)
        world.fake.write(stale.file.incoming_key, BYTES)
        kept = _begin(world)
        _put(kept.url, BYTES)
        ready = _complete(world, kept.file.pk)
        clock.advance(25 * 3600)
        fresh = _begin(world)
        out = io.StringIO()
        call_command("kit_storage_sweep", stdout=out)
    assert "지운 올리기 1" in out.getvalue()
    with with_tenant(world.hanbit):
        statuses = dict(StoredFile.objects.values_list("pk", "status"))
    assert statuses == {stale.file.pk: "deleted", ready.pk: "ready", fresh.file.pk: "pending"}
    assert world.fake.read(stale.file.incoming_key) is None


# --- local 어댑터 ---


def test_local_adapter_roundtrip(tmp_path: Path) -> None:
    local = make(
        LocalStorage,
        {"ROOT": str(tmp_path), "SIGNING_KEY": "s3cr3t-signing"},
        account=AccountRef("storage.backend", "local", "default", "local-test"),
    )
    stat = local.put("t1/docs/A1", iter([b"ab", b"cd"]), "text/plain")
    assert stat.size == 4
    assert b"".join(local.open("t1/docs/A1")) == b"abcd"
    assert local.stat("t1/docs/A1").etag != local.put("t1/docs/A1", [b"abce"], "text/plain").etag
    local.delete("t1/docs/A1")
    local.delete("t1/docs/A1")  # 멱등
    with pytest.raises(ObjectMissing):
        local.open("t1/docs/A1")
    for bad in ("../x", "t1/../../etc", "/abs", "t1//x", "t1/a.b"):
        with pytest.raises(ObjectMissing):
            local.put(bad, [b"x"], "text/plain")
    assert not any(p.name.startswith(".put-") for p in tmp_path.rglob("*"))
    assert "s3cr3t" not in repr(local)
    assert "s3cr3t" not in local.signed_url("t1/docs/A1")


# --- KitFileField·attach ---


def test_kit_file_field_keeps_purpose_in_migrations() -> None:
    field = KitFileField("docs")
    _, _, _, kwargs = field.deconstruct()
    assert kwargs["purpose"] == "docs"
    assert "to" not in kwargs
    assert field.remote_field.on_delete is models.PROTECT
    assert field.remote_field.related_name == "+"


def test_attach_takes_only_ready_files_of_the_purpose(world: World) -> None:
    pending = _begin(world)
    ready = _begin(world)
    _put(ready.url, BYTES)
    _complete(world, ready.file.pk)
    with with_tenant(world.hanbit):
        assert attach(web(world.director), ready.file.pk, "docs").pk == ready.file.pk
        for file_id, purpose in ((pending.file.pk, "docs"), (ready.file.pk, "other")):
            with pytest.raises(UploadRejected) as caught:
                attach(web(world.director), file_id, purpose)
            assert caught.value.fields == {"file": ["invalid_file"]}
        with pytest.raises(NotFound):
            attach(web(world.director), "NOPE", "docs")
    with with_tenant(world.dasom), pytest.raises(NotFound):
        attach(web(world.director), ready.file.pk, "docs")  # 다른 테넌트 문맥


# --- 병합 전 리뷰 고침(영역 B): complete 경합·기록 계정·삭제 실패 ---


def test_complete_race_loser_keeps_winners_file(world: World) -> None:
    """읽던 A 가 멈춘 사이 B 가 정상 바이트로 끝내도, 실패한 A 가 B 의 불변 객체를 지우지 않는다.

    행이 ready 면 객체가 있어야 하고, 객체가 없으면 행도 ready 가 아니어야 한다."""
    upload = _begin(world)
    world.fake.write(upload.file.incoming_key, b"x" * len(BYTES))

    def interleave(key: str, n: int) -> None:
        if key != upload.file.incoming_key:
            return
        world.fake.on_chunk = None
        world.fake.write(key, BYTES)
        _complete(world, upload.file.pk)  # B 가 정상 바이트로 끝낸다

    world.fake.on_chunk = interleave
    with slots.backend.override(world.fake), pytest.raises(UploadMismatch):
        _complete(world, upload.file.pk)
    with with_tenant(world.hanbit):
        status = StoredFile.objects.get(pk=upload.file.pk).status
    assert (status == "ready") == (world.fake.read(upload.file.key) is not None)


def _one_account_kit(**accounts: str) -> dict[str, object]:
    return {
        **_kit(),
        "SLOTS": {"storage.backend": "fake"},
        "ADAPTERS": {
            "storage.backend": {
                "fake": {alias: {"ID": account_id} for alias, account_id in accounts.items()}
            }
        },
    }


@pytest.fixture
def unbound() -> World:
    """바인딩 override 없이 설정으로만 어댑터를 푸는 세계(기록 계정 시험)."""
    hanbit = Tenant.objects.create(slug="hanbit", name="한빛")
    dasom = Tenant.objects.create(slug="dasom", name="다솜")
    director = member(hanbit, "director", "admin")
    viewer = member(hanbit, "viewer", "viewer")
    for_this_test(PURPOSES.override({"docs": DOCS}))
    return World(hanbit, dasom, director, viewer, FakeStorage())


def _acct(account_id: str) -> FakeStorage:
    return FakeStorage(account=AccountRef("storage.backend", "fake", "default", account_id))


def test_storage_uses_the_recorded_account_not_the_new_binding(unbound: World) -> None:
    """기록한 계정 A 의 바이트는 설정이 B 로 바뀌어도 A 에서 읽고·서명하고·지운다."""
    world = unbound
    with override_settings(SANDCORP_KIT=_one_account_kit(default="acct-a")):
        upload = _begin(world)
        _acct("acct-a").write(upload.file.incoming_key, BYTES)
        stored = _complete(world, upload.file.pk)
    assert (stored.adapter, stored.account_id) == ("fake", "acct-a")
    other = _acct("acct-b")
    other.write(stored.key, b"WRONG ACCOUNT CONTENT")
    moved = _one_account_kit(default="acct-b", legacy="acct-a")  # default 는 이제 다른 계정
    with override_settings(SANDCORP_KIT=moved), with_tenant(world.hanbit):
        assert service.read_bytes(stored) == BYTES
        url = service.download_url(web(world.viewer), stored.pk)
        assert Client().get(url).status_code == 403  # 서명이 옛 계정 몫이라 지금 계정의 끝점은 거부
        service.delete_file(web(world.director), stored.pk)
    assert _acct("acct-a").read(stored.key) is None
    assert other.read(stored.key) == b"WRONG ACCOUNT CONTENT"  # 다른 계정의 바이트는 그대로


def test_recorded_account_gone_is_an_error_not_a_substitute(unbound: World) -> None:
    world = unbound
    with override_settings(SANDCORP_KIT=_one_account_kit(default="acct-a")):
        upload = _begin(world)
        _acct("acct-a").write(upload.file.incoming_key, BYTES)
        stored = _complete(world, upload.file.pk)
    _acct("acct-b").write(stored.key, b"WRONG ACCOUNT CONTENT")
    with (
        override_settings(SANDCORP_KIT=_one_account_kit(default="acct-b")),
        with_tenant(world.hanbit),
    ):
        with pytest.raises(RecordedAccountMissing):
            service.read_bytes(stored)
        with pytest.raises(RecordedAccountMissing):
            service.delete_file(web(world.director), stored.pk)
        assert (
            StoredFile.objects.get(pk=stored.pk).status == "ready"
        )  # 지우지 못했으면 지운 것이 아니다


class OutageStorage(FakeStorage):
    """`down` 인 동안 delete 가 실패하는 fake(일시적 저장소 장애)."""

    down = False

    def delete(self, key: str) -> None:
        if self.down:
            raise OSError("temporary storage outage")
        super().delete(key)


def test_failed_byte_delete_keeps_the_file_retryable(world: World) -> None:
    """바이트 삭제가 실패하면 삭제 전체가 되돌아가 다시 지울 수 있다."""
    storage = OutageStorage()
    with slots.backend.override(storage), with_tenant(world.hanbit):
        upload = service.begin_upload(
            web(world.director),
            "docs",
            name="a.txt",
            size=len(BYTES),
            content_type="text/plain",
            sha256=SHA,
        )
        storage.write(upload.file.incoming_key, BYTES)
        stored = service.complete(web(world.director), upload.file.pk)
        storage.down = True
        with pytest.raises(OSError, match="outage"):
            service.delete_file(web(world.director), stored.pk)
        assert StoredFile.objects.get(pk=stored.pk).status == "ready"  # 삭제로 확정하지 않았다
        storage.down = False
        service.delete_file(web(world.director), stored.pk)  # 재시도가 통한다
        assert StoredFile.objects.get(pk=stored.pk).status == "deleted"
    assert storage.read(stored.key) is None


def test_sweep_retries_a_stale_upload_whose_delete_failed(world: World) -> None:
    storage = OutageStorage()
    clock = FixedClock()
    with use_clock(clock), slots.backend.override(storage), with_tenant(world.hanbit):
        upload = service.begin_upload(
            web(world.director),
            "docs",
            name="a.txt",
            size=len(BYTES),
            content_type="text/plain",
            sha256=SHA,
        )
        storage.write(upload.file.incoming_key, BYTES)
        clock.advance(25 * 3600)
        storage.down = True
        with pytest.raises(OSError, match="outage"):
            service.sweep()
        storage.down = False
        assert service.sweep() == 1
    assert storage.read(upload.file.incoming_key) is None


# --- 서명 주소의 기준 주소 `STORAGE["PUBLIC_BASE_URL"]`(#207) ---

BASE = "https://example.test"


def _based(value: object) -> override_settings:
    return override_settings(SANDCORP_KIT={**_kit(), "STORAGE": {"PUBLIC_BASE_URL": value}})


@pytest.mark.parametrize("value", [BASE, BASE + "/"])
def test_public_base_url_makes_signed_urls_absolute(world: World, value: str) -> None:
    with _based(value):
        upload = _begin(world)  # 요청 밖(봇·도구 호출) — `Host` 머리가 없어도 설정에서만 온다
        assert upload.url.startswith(f"{BASE}/kit/storage/o/")
        assert _put(upload.url, BYTES).status_code == 200
        stored = _complete(world, upload.file.pk)
        with with_tenant(world.hanbit):
            url = service.download_url(web(world.viewer), stored.pk)
        assert url.startswith(f"{BASE}/kit/storage/o/")
        got = Client().get(url)
        assert got.status_code == 200
        assert b"".join(got.streaming_content) == BYTES  # type: ignore[attr-defined]
        assert Client().get(url + "x").status_code == 403


@pytest.mark.parametrize("section", [{}, {"PUBLIC_BASE_URL": ""}, {"PUBLIC_BASE_URL": None}])
def test_without_public_base_url_signed_urls_stay_relative(
    world: World, section: dict[str, object]
) -> None:
    with override_settings(SANDCORP_KIT={**_kit(), "STORAGE": section}):
        assert _begin(world).url.startswith("/kit/storage/o/")
        assert checks.check_public_base_url() == []


def test_public_base_url_does_not_change_what_is_signed(world: World) -> None:
    key = f"{world.hanbit.pk}/_incoming/A1"
    with use_clock(FixedClock()), with_tenant(world.hanbit):
        relative = service.sign(world.fake, key, "GET", filename="a.txt")
        with _based(BASE):
            absolute = service.sign(world.fake, key, "GET", filename="a.txt")
    assert absolute == BASE + relative


def test_signed_url_verifies_whether_or_not_the_base_is_set(world: World) -> None:
    """기준 주소는 서명 밖이다 — 설정을 켜거나 바꿔도 이미 낸 주소는 그대로 통한다."""
    relative = _begin(world).url
    with _based("https://other.example.test:8443"):
        assert _put(relative, BYTES).status_code == 200
        absolute = _begin(world).url
    assert absolute.startswith("https://other.example.test:8443/kit/storage/o/")
    assert _put(absolute, BYTES).status_code == 200


@pytest.mark.parametrize(
    "value",
    [
        "http://example.test",
        "http://localhost:8000",
        "example.test",
        "//example.test",
        "https://",
        "https://example.test/app",
        "https://example.test//",
        "https://example.test?x=1",
        "https://example.test?",
        "https://example.test#top",
        "https://user:pw@example.test",
        "https://example.test:99999",
        "https://exa mple.test",
        "https://.",
        "https://-",
        "https://.example.test",
        "https://example..test",
        "https://-example.test",
        "https://example-.test",
        "https://" + "a" * 64 + ".test",
        "https://[.]",
        "https://[1:2]",
        "https://example.test:0",
        "https://example.test:00443",
        "https://example.test:65536",
        "https://example.test\n",
        42,
    ],
)
@pytest.mark.parametrize("debug", [False, True])
def test_check_rejects_a_public_base_url_that_is_not_an_https_origin(
    world: World, value: object, debug: bool
) -> None:
    with _based(value), override_settings(DEBUG=debug):
        found = checks.check_public_base_url()
        assert [m.id for m in found] == ["kit_storage.E001"]
        assert "pw" not in found[0].msg
        with pytest.raises(KitConfigError):  # 점검을 건너뛰어도 틀린 주소를 내지 않는다
            _begin(world)


@pytest.mark.parametrize(
    "value",
    [
        BASE,
        BASE + "/",
        "https://files.example.test:8443",
        "https://[2001:db8::1]",
        "https://[::ffff:192.0.2.1]:1",
        "https://192.0.2.1:65535",
        "https://localhost",
        "https://xn--9t4b11yi5a.test",
        "https://a-b.c--d.test.",
        "https://" + "a" * 63 + ".test",
    ],
)
def test_check_accepts_https_origins(value: str) -> None:
    with _based(value):
        assert checks.check_public_base_url() == []
