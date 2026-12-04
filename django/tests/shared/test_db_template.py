"""시험 DB 템플릿(tests/db_template.py)의 해시 — 스키마를 정하는 파일이 바뀌면 이름이 바뀐다."""

from pathlib import Path

from tests import db_template


def _tree(root: Path) -> Path:
    app = root / "src" / "sandcorp_kit" / "core"
    (app / "migrations").mkdir(parents=True)
    (app / "migrations" / "0001_initial.py").write_text("from sandcorp_kit.core import phone\n")
    (app / "phone.py").write_text("COUNTRY = 82\n")
    (app / "views.py").write_text("x = 1\n")
    web = root / "example" / "web" / "migrations"
    web.mkdir(parents=True)
    (web / "0001_other.py").write_text("")
    return app


def test_schema_files_cover_migrations_and_what_they_import(tmp_path: Path) -> None:
    _tree(tmp_path)

    names = [p.relative_to(tmp_path).as_posix() for p in db_template.schema_files(tmp_path)]

    assert names == [
        "src/sandcorp_kit/core/migrations/0001_initial.py",
        "src/sandcorp_kit/core/phone.py",
    ]


def test_fingerprint_follows_schema_files_only(tmp_path: Path) -> None:
    app = _tree(tmp_path)
    first = db_template.fingerprint(root=tmp_path)

    (app / "views.py").write_text("x = 2\n")
    assert db_template.fingerprint(root=tmp_path) == first

    (app / "phone.py").write_text("COUNTRY = 1\n")
    assert db_template.fingerprint(root=tmp_path) != first
