"""파일 저장소 서비스(spec/modules/storage.md 「올리기」·「권한」).

입구(HTTP `storage.http`, 데모 화면, 관리 명령 `kit_storage_sweep`)는 모두 이 함수들을 부른다 —
권한·테넌트 접두어·「PUT 은 임시 키에만」 규칙이 여기 한 자리에 있다.

올리기: `begin_upload` → 클라이언트가 서명된 PUT 으로 임시 키 `<tenant>/_incoming/<ULID>` 에 올림
→ `complete` 가 임시 객체를 **한 번** 읽으며 크기·sha256·형식을 계산하는 동시에 같은 바이트를
불변 키 `<tenant>/<purpose>/<ULID>` 로 흘려 올린다 → 맞으면 ready, 틀리면 불변 키 객체를 지운다.
검증한 바이트와 불변 키 바이트가 같은 스트림이라 읽는 도중 임시 객체를 덮어써도 소용없다.
`SANDCORP_KIT["STORAGE"]["SERVER_COPY"]` 이고 어댑터가 `server_copy` 능력이면, 읽어 검증한 뒤
검증 전에 본 etag 를 조건으로 서버 복사하고 복사본을 다시 읽어 해시를 재확인한다.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from datetime import timedelta
from typing import cast

from django.db import transaction

from sandcorp_kit.core.clock import now
from sandcorp_kit.core.conf import kit_settings, tenancy
from sandcorp_kit.core.context import current_tenant
from sandcorp_kit.core.errors import NotFound, NotPermitted
from sandcorp_kit.core.events import declare_event, emit
from sandcorp_kit.core.ext import Adapter
from sandcorp_kit.core.ids import new_ulid
from sandcorp_kit.core.principal import Principal
from sandcorp_kit.core.transitions import DONE, OPEN, Edge, StateMachine
from sandcorp_kit.perm.check import require
from sandcorp_kit.storage import slots
from sandcorp_kit.storage.backends import (
    SERVER_COPY,
    CopyRefused,
    Method,
    ObjectMissing,
    PutLimits,
    StorageBackend,
)
from sandcorp_kit.storage.errors import UploadMismatch, UploadRejected
from sandcorp_kit.storage.models import StoredFile
from sandcorp_kit.storage.policy import Purpose, registered
from sandcorp_kit.storage.sniff import matches

FILE_READY = declare_event("storage.file.ready")
FILE_DELETED = declare_event("storage.file.deleted")

INCOMING = "_incoming"
URL_EXPIRES = 300
_SHA256 = re.compile(r"[0-9a-f]{64}")

_S = StoredFile.Status
FILES = StateMachine(
    StoredFile,
    kinds={_S.PENDING: OPEN, _S.READY: OPEN, _S.DELETED: DONE},
    initial={_S.PENDING},
    edges={
        "ready": Edge({_S.PENDING}, _S.READY),
        "delete": Edge({_S.PENDING, _S.READY}, _S.DELETED),
    },
)


def _conf() -> Mapping[str, object]:
    return cast(Mapping[str, object], kit_settings().get("STORAGE", {}))


def server_copy_enabled() -> bool:
    return bool(_conf().get("SERVER_COPY", False))


# --- 서명 — 모든 입구가 이것만 쓴다 ---


def sign(
    backend: StorageBackend,
    key: str,
    method: Method,
    *,
    filename: str | None = None,
    limits: PutLimits | None = None,
) -> str:
    """서명 주소. 키는 문맥 테넌트 접두어여야 하고, PUT 은 임시 키에만 낸다."""
    tenant, _, rest = key.partition("/")
    if tenant != str(current_tenant().pk):
        raise NotPermitted("다른 테넌트의 키는 서명하지 않는다")
    if method == "PUT" and not rest.startswith(f"{INCOMING}/"):
        raise NotPermitted("PUT 서명은 임시 키에만 낸다")
    return backend.signed_url(key, method, expires=URL_EXPIRES, filename=filename, limits=limits)


# --- 올리기 ---


@dataclass(frozen=True, slots=True)
class Upload:
    file: StoredFile
    url: str
    method: str = "PUT"
    headers: dict[str, str] = field(default_factory=dict)


def _adapter(backend: StorageBackend) -> Adapter:
    assert isinstance(backend, Adapter)  # Slot 경계가 만든 인스턴스는 언제나 Adapter
    return backend


def recorded_backend(stored: StoredFile) -> StorageBackend:
    """파일이 바이트를 둔 (어댑터, 계정)의 어댑터 — 지금 바인딩이 아니다(M0.1 「기록 해석」).

    계정이 설정에서 사라졌으면 `RecordedAccountMissing` — 다른 계정으로 대신하지 않는다."""
    return slots.backend.resolve_recorded(
        None,
        tenant=current_tenant() if tenancy() == "multi" else None,
        adapter=stored.adapter,
        account_id=stored.account_id,
    )


def _policy(name: str) -> Purpose:
    found = registered(name)
    if found is None:
        raise UploadRejected("모르는 purpose", fields={"purpose": ["unknown"]})
    return found


def _who(principal: Principal) -> str:
    return principal.user_id or principal.sub


def begin_upload(
    principal: Principal,
    purpose: str,
    *,
    name: str,
    size: int,
    content_type: str,
    sha256: str,
    related: str = "",
) -> Upload:
    policy = _policy(purpose)
    require(principal, policy.write_scope)
    problems: dict[str, list[str]] = {}
    if not 0 < size <= policy.max_size:
        problems["size"] = ["too_large" if size > policy.max_size else "invalid"]
    if content_type not in policy.content_types:
        problems["content_type"] = ["not_allowed"]
    if not _SHA256.fullmatch(sha256):
        problems["sha256"] = ["invalid"]
    if not name or len(name) > 255 or "/" in name or "\\" in name:
        problems["name"] = ["invalid"]
    if problems:
        raise UploadRejected("올릴 수 없는 파일", fields=problems)
    tenant = current_tenant()
    backend = slots.backend.resolve()
    ref = _adapter(backend).account
    stored = StoredFile(
        key=f"{tenant.pk}/{policy.name}/{new_ulid()}",
        incoming_key=f"{tenant.pk}/{INCOMING}/{new_ulid()}",
        name=name,
        size=size,
        content_type=content_type,
        sha256=sha256,
        owner=_who(principal),
        purpose=policy.name,
        related=related,
        adapter=ref.adapter,
        account_id=ref.id,
        created_at=now(),
    )
    FILES.check_initial(_S.PENDING, stored)
    stored.save(force_insert=True)
    limits = PutLimits(content_type, size)
    url = sign(backend, stored.incoming_key, "PUT", limits=limits)
    return Upload(stored, url, headers={"Content-Type": content_type})


def get_file(principal: Principal, file_id: str, *, scope: str = "read") -> StoredFile:
    """문맥 테넌트의 파일. 다른 테넌트·지운 파일은 없는 것과 같다. `scope` 는 read·write."""
    stored = StoredFile.objects.filter(pk=file_id).exclude(status=_S.DELETED).first()
    if stored is None:
        raise NotFound("파일이 없다")
    policy = _policy(stored.purpose)
    require(principal, policy.read_scope if scope == "read" else policy.write_scope, stored)
    return stored


class _Tee:
    """임시 객체 청크를 흘려 보내며 크기·sha256·머리 바이트를 센다(한 번 읽기)."""

    def __init__(self, chunks: Iterator[bytes], limit: int) -> None:
        self._chunks = chunks
        self._limit = limit
        self.size = 0
        self.hash = hashlib.sha256()
        self.head = b""

    def __iter__(self) -> Iterator[bytes]:
        for chunk in self._chunks:
            self.size += len(chunk)
            if self.size > self._limit:
                raise UploadMismatch("선언한 크기보다 크다", extra={"reason": "size"})
            self.hash.update(chunk)
            if len(self.head) < 512:
                self.head += chunk[: 512 - len(self.head)]
            yield chunk


def _verify(stored: StoredFile, tee: _Tee) -> None:
    if tee.size != stored.size:
        raise UploadMismatch("선언한 크기와 다르다", extra={"reason": "size"})
    if tee.hash.hexdigest() != stored.sha256:
        raise UploadMismatch("선언한 sha256 과 다르다", extra={"reason": "sha256"})
    if not matches(tee.head, stored.content_type):
        raise UploadMismatch("바이트 형식이 선언과 다르다", extra={"reason": "content_type"})


def _drain(tee: _Tee) -> None:
    for _ in tee:
        pass


def _write_verified(backend: StorageBackend, stored: StoredFile) -> None:
    try:
        source = backend.open(stored.incoming_key)
        if server_copy_enabled() and SERVER_COPY in _adapter(backend).capabilities:
            etag = backend.stat(stored.incoming_key).etag
            tee = _Tee(source, stored.size)
            _drain(tee)
            _verify(stored, tee)
            try:
                backend.copy(stored.incoming_key, stored.key, if_match=etag)
            except CopyRefused:
                raise UploadMismatch(
                    "검증 뒤 임시 객체가 바뀌었다", extra={"reason": "changed"}
                ) from None
            again = _Tee(backend.open(stored.key), stored.size)
            _drain(again)
            if again.size != stored.size or again.hash.hexdigest() != stored.sha256:
                raise UploadMismatch("복사본 재확인이 다르다", extra={"reason": "changed"})
        else:
            tee = _Tee(source, stored.size)
            backend.put(stored.key, tee, stored.content_type)
            _verify(stored, tee)
    except ObjectMissing:
        raise UploadMismatch("올린 객체가 없다", extra={"reason": "missing"}) from None
    except UploadMismatch:
        backend.delete(stored.key)
        raise


def complete(principal: Principal, file_id: str) -> StoredFile:
    """임시 객체를 검증해 불변 키로 옮기고 ready. 이미 ready 면 그대로(멱등).

    행 잠금 안에서 쓰고 검증하고 ready 로 올린다 — 같은 파일의 동시 complete 는 줄을 서서,
    먼저 끝난 쪽의 불변 객체를 뒤에 실패한 쪽이 덮어쓰거나 지우지 못한다."""
    stored = get_file(principal, file_id, scope="write")
    if stored.status == _S.READY:
        return stored
    FILES.check(stored.status, "ready")
    policy = _policy(stored.purpose)
    backend = recorded_backend(stored)
    with transaction.atomic():
        locked = StoredFile.objects.select_for_update().filter(pk=stored.pk).first()
        if locked is None or locked.status == _S.DELETED:
            raise NotFound("파일이 없다")
        if locked.status == _S.READY:
            return locked  # 기다리는 사이 다른 요청이 끝냈다
        _write_verified(backend, locked)
        at = now()
        retain_until = None if policy.retain is None else at + policy.retain
        FILES.transition_or_raise(
            StoredFile.objects, locked.pk, "ready", ready_at=at, retain_until=retain_until
        )
        FILES.mirror(stored, "ready", ready_at=at, retain_until=retain_until)
        emit(
            FILE_READY,
            payload={"file": stored.pk, "purpose": stored.purpose},
            aggregate=stored,
            actor=principal,
        )
        backend.delete(stored.incoming_key)
    return stored


def put_bytes(
    principal: Principal | None,
    purpose: str,
    *,
    name: str,
    data: bytes,
    content_type: str,
    related: str = "",
) -> StoredFile:
    """서버가 만든 바이트(문서 PDF 등)를 바로 ready 파일로 둔다 — 임시 키를 거치지 않는다.

    크기·형식은 `begin_upload` 와 같은 정책으로 거르고 바이트 머리가 선언 형식과 맞아야 한다.
    `principal` 이 있으면 purpose 의 쓰기 스코프를 확인하고, 없으면(주기 작업의 재시도)
    호출한 서비스가 이미 권한을 확인한 것으로 본다. 어댑터에 쓴 뒤 행을 ready 로 올리고,
    중간에 실패하면 바이트를 지운다."""
    policy = _policy(purpose)
    if principal is not None:
        require(principal, policy.write_scope)
    problems: dict[str, list[str]] = {}
    if not 0 < len(data) <= policy.max_size:
        problems["size"] = ["too_large" if len(data) > policy.max_size else "invalid"]
    if content_type not in policy.content_types or not matches(data[:512], content_type):
        problems["content_type"] = ["not_allowed"]
    if not name or len(name) > 255 or "/" in name or "\\" in name:
        problems["name"] = ["invalid"]
    if problems:
        raise UploadRejected("올릴 수 없는 파일", fields=problems)
    tenant = current_tenant()
    backend = slots.backend.resolve()
    ref = _adapter(backend).account
    stored = StoredFile(
        key=f"{tenant.pk}/{policy.name}/{new_ulid()}",
        incoming_key=f"{tenant.pk}/{INCOMING}/{new_ulid()}",
        name=name,
        size=len(data),
        content_type=content_type,
        sha256=hashlib.sha256(data).hexdigest(),
        owner="" if principal is None else _who(principal),
        purpose=policy.name,
        related=related,
        adapter=ref.adapter,
        account_id=ref.id,
        created_at=now(),
    )
    FILES.check_initial(_S.PENDING, stored)
    stored.save(force_insert=True)
    try:
        backend.put(stored.key, iter([data]), content_type)
        at = now()
        retain_until = None if policy.retain is None else at + policy.retain
        with transaction.atomic():
            FILES.transition_or_raise(
                StoredFile.objects, stored.pk, "ready", ready_at=at, retain_until=retain_until
            )
            FILES.mirror(stored, "ready", ready_at=at, retain_until=retain_until)
            emit(
                FILE_READY,
                payload={"file": stored.pk, "purpose": stored.purpose},
                aggregate=stored,
                actor=principal,
            )
    except BaseException:
        backend.delete(stored.key)
        raise
    return stored


def read_bytes(stored: StoredFile) -> bytes:
    """ready 파일의 바이트(서버 안에서 쓴다 — 권한은 부른 쪽이 `get_file` 로 확인한다)."""
    if stored.status != _S.READY:
        raise NotFound("파일이 없다")
    return b"".join(recorded_backend(stored).open(stored.key))


def download_url(principal: Principal, file_id: str) -> str:
    stored = get_file(principal, file_id)
    if stored.status != _S.READY:
        raise NotFound("파일이 없다")
    return sign(recorded_backend(stored), stored.key, "GET", filename=stored.name)


def delete_file(principal: Principal, file_id: str) -> None:
    stored = get_file(principal, file_id, scope="write")
    _delete(stored, principal)


def discard_file(stored: StoredFile) -> None:
    """서버가 만들었다가 쓰지 않게 된 파일을 지운다(권한 확인 없음 — 만든 서비스가 부른다)."""
    _delete(stored, None)


def _delete(stored: StoredFile, principal: Principal | None) -> None:
    """`deleted` 로 옮기고 바이트를 지운다 — 한 트랜잭션이다. 바이트 삭제가 실패하면 전이·사건이
    함께 되돌아가 행이 그대로(ready·pending)라 다시 지울 수 있다(sweep 도 pending 을 다시 본다).
    「deleted 인데 원본이 남은」 상태를 만들지 않는다."""
    backend = recorded_backend(stored)
    at = now()
    with transaction.atomic():
        FILES.transition_or_raise(StoredFile.objects, stored.pk, "delete", deleted_at=at)
        FILES.mirror(stored, "delete", deleted_at=at)
        emit(
            FILE_DELETED,
            payload={"file": stored.pk, "purpose": stored.purpose},
            aggregate=stored,
            actor=principal,
        )
        backend.delete(stored.key)
        backend.delete(stored.incoming_key)


def sweep(older_than: timedelta = timedelta(days=1)) -> int:
    """문맥 테넌트의 처리 안 된 올리기(pending, `older_than` 지남)를 지운다 — 지운 수.

    한 파일의 삭제가 실패해도 나머지는 계속 지우고, 끝에 첫 실패를 다시 던진다(실패한 행은
    pending 그대로라 다음 정리가 다시 본다)."""
    cutoff = now() - older_than
    stale = StoredFile.objects.filter(status=_S.PENDING, created_at__lt=cutoff).order_by("pk")
    count = 0
    failure: Exception | None = None
    for stored in stale:
        try:
            _delete(stored, None)
        except Exception as error:  # 한 파일의 장애가 나머지 정리를 막지 않게 모았다가 던진다
            failure = failure or error
            continue
        count += 1
    if failure is not None:
        raise failure
    return count
