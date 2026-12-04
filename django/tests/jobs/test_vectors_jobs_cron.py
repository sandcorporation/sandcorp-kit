"""벡터 `jobs/cron.json` — 직전·다음 회차와 틀린 식 거부."""

from datetime import UTC, datetime

import pytest

from sandcorp_kit.core.errors import KitError
from sandcorp_kit.jobs.cron import parse
from tests.vectors import Case, cases, load


def _iso(value: datetime | None) -> str | None:
    return None if value is None else value.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


@pytest.mark.parametrize("case", cases(load("jobs/cron.json"), {"cron", "tz", "at"}))
def test_cron(case: Case) -> None:
    at = datetime.fromisoformat(case["at"])
    try:
        cron = parse(case["cron"], case["tz"])
    except KitError as error:
        got: dict[str, object] = {"error": error.code}
    else:
        got = {"previous": _iso(cron.previous(at)), "next": _iso(cron.next(at))}
    assert got == case["expect"]
