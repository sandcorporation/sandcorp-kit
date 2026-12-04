import os
import time

import pytest

if os.environ.get("EXPECT_DB") == "postgresql:15":
    raise RuntimeError("probe: PG15 칸만 수집 단계에서 실패")


@pytest.mark.parametrize("n", range(8))
def test_probe_slow(n: int) -> None:
    time.sleep(8)
