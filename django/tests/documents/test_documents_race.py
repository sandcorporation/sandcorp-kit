"""연번 동시 발행 — 두 연결 이상(PostgreSQL·MySQL). SQLite 는 행 잠금이 없어 건너뛴다.

같은 테넌트·종류·연도에서 서로 다른 멱등 키로 동시에 발행해도 번호가 겹치지도 비지도
않고, 같은 멱등 키의
동시 요청은 한 문서로 모인다(테넌트 행 잠금이 최댓값 읽기와 삽입을 직렬화한다).
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterator
from contextlib import ExitStack

import pytest
from django.db import connection

from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.documents import service
from sandcorp_kit.documents.models import Document
from tests.documents_helpers import QUOTE, Books, open_books

pytestmark = pytest.mark.django_db(transaction=True)

WAIT = 20


@pytest.fixture
def books() -> Iterator[Books]:
    with ExitStack() as stack:
        yield open_books(stack)


@pytest.fixture(autouse=True)
def _server_db() -> None:
    if connection.vendor == "sqlite":
        pytest.skip("SQLite 는 행 잠금이 없다 — PostgreSQL·MySQL 칸에서 돈다")


def run_together(calls: list[Callable[[], object]]) -> list[object]:
    """호출을 한꺼번에 시작하고 결과(값 또는 예외)를 순서대로 돌려준다."""
    gate = threading.Barrier(len(calls))
    out: list[object] = [None] * len(calls)

    def runner(index: int, call: Callable[[], object]) -> None:
        try:
            gate.wait(WAIT)
            out[index] = call()
        except Exception as error:  # 결과로 돌려준다
            out[index] = error
        finally:
            connection.close()

    threads = [threading.Thread(target=runner, args=(i, c)) for i, c in enumerate(calls)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(WAIT)
        assert not thread.is_alive()
    return out


def test_concurrent_issue_numbers_are_unique_and_gapless(books: Books) -> None:
    def ask(key: str) -> Callable[[], object]:
        def call() -> object:
            with with_tenant(books.hanbit):
                return service.issue(books.who(), "quote", QUOTE, key=key)

        return call

    results = run_together([ask(f"k{i}") for i in range(6)])
    docs = [r for r in results if isinstance(r, Document)]
    assert len(docs) == 6, results
    assert sorted(d.seq for d in docs) == [1, 2, 3, 4, 5, 6]
    assert len({d.number for d in docs}) == 6


def test_same_key_concurrently_is_one_document(books: Books) -> None:
    def call() -> object:
        with with_tenant(books.hanbit):
            return service.issue(books.who(), "quote", QUOTE, key="same")

    results = run_together([call, call, call])
    docs = [r for r in results if isinstance(r, Document)]
    assert len(docs) == 3, results
    assert {d.pk for d in docs} == {docs[0].pk}
    assert len(books.docs()) == 1 and books.docs()[0].status == "issued"
