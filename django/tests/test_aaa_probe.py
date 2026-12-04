import os


def test_probe() -> None:
    assert os.environ.get("EXPECT_DB") != "postgresql:15"
