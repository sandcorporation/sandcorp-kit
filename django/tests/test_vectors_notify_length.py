"""벡터 `notify/sms-length.json` — EUC-KR 바이트·SMS/LMS·거부."""

import pytest

from sandcorp_kit.core.errors import KitError
from sandcorp_kit.notify.length import euckr_length, text_kind
from tests.vectors import Case, cases, load


@pytest.mark.parametrize("case", cases(load("notify/sms-length.json"), {"repeat"}))
def test_sms_length(case: Case) -> None:
    text = "".join(char * count for char, count in case["repeat"])
    try:
        got: dict[str, object] = {"kind": text_kind(text), "bytes": euckr_length(text)}
    except KitError as error:
        got = {"error": error.code}
        if "position" in error.extra:
            got["position"] = int(error.extra["position"])
        if "bytes" in error.extra:
            got["bytes"] = int(error.extra["bytes"])
    assert got == case["expect"]
