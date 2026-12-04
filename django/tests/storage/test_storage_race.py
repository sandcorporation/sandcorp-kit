"""같은 파일의 동시 complete — 두 연결 이상(PostgreSQL·MySQL). SQLite 는 행 잠금이 없어 건너뛴다.

읽던 A 가 멈춘 사이 올린 사람이 정상 바이트로 임시 객체를 바꾸고 B 가 complete 를 부른다.
A 가 틀린 바이트를 끝까지 읽고 실패해도, 행 잠금이 B 를 A 뒤로 세우므로 B 가 끝낸 불변 객체를
A 가 덮어쓰거나 지우지 않는다 — 끝에는 행도 ready, 객체도 정상 바이트다.
"""

from __future__ import annotations

import threading
from collections.abc import Iterator

import pytest
from django.db import connection

from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.storage import service, slots
from sandcorp_kit.storage.errors import UploadMismatch
from sandcorp_kit.storage.fake import FakeStorage
from sandcorp_kit.storage.models import StoredFile
from tests.state_backends import wait_blocked
from tests.storage.test_storage import BYTES, World, _begin, web, world

pytestmark = pytest.mark.django_db(transaction=True)

WAIT = 20
__all__ = ["world"]  # 고정물 재수출


@pytest.fixture(autouse=True)
def _server_db() -> None:
    if connection.vendor == "sqlite":
        pytest.skip("SQLite 는 행 잠금이 없다 — PostgreSQL·MySQL 칸에서 돈다")


@pytest.fixture
def storage(world: World) -> Iterator[FakeStorage]:
    racing = FakeStorage(chunk=8)
    with slots.backend.override(racing):
        yield racing


def test_loser_of_concurrent_complete_cannot_delete_the_winners_object(
    world: World, storage: FakeStorage
) -> None:
    upload = _begin(world)
    storage.write(upload.file.incoming_key, b"x" * len(BYTES))  # A 가 읽을 틀린 바이트
    paused = threading.Event()
    resume = threading.Event()

    def pause_first_chunk(key: str, n: int) -> None:
        if key == upload.file.incoming_key and n == 1 and not paused.is_set():
            paused.set()
            assert resume.wait(WAIT)

    storage.on_chunk = pause_first_chunk
    outcome: dict[str, object] = {}

    def run(name: str) -> None:
        try:
            with with_tenant(world.hanbit):
                outcome[name] = service.complete(web(world.director), upload.file.pk)
        except Exception as error:  # 결과로 돌려준다
            outcome[name] = error
        finally:
            connection.close()

    first = threading.Thread(target=run, args=("a",))
    first.start()
    assert paused.wait(WAIT)
    storage.write(upload.file.incoming_key, BYTES)  # 올린 사람이 정상 바이트로 바꾼다
    second = threading.Thread(target=run, args=("b",))
    second.start()
    # B 는 A 의 행 잠금 뒤에서 기다린다(잠금이 없으면 서버가 잠금 대기를 보이기 전에 끝난다)
    wait_blocked(lambda: not second.is_alive())
    resume.set()
    first.join(WAIT)
    second.join(WAIT)
    assert not first.is_alive()
    assert not second.is_alive()
    assert isinstance(outcome["a"], UploadMismatch)
    assert isinstance(outcome["b"], StoredFile)
    with with_tenant(world.hanbit):
        assert StoredFile.objects.get(pk=upload.file.pk).status == "ready"
    assert storage.read(upload.file.key) == BYTES
