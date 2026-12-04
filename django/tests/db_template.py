"""시험 DB 를 마이그레이션하지 않고 만든다: PostgreSQL 은 템플릿 복제, MySQL 은 덤프 싣기.

시험 DB 만들기의 거의 전부는 마이그레이션 상태 렌더링(파이썬 CPU)이다 — 로컬 4.7초,
템플릿에서 복제하면 0.2초. `KIT_TEST_DB_TEMPLATE=1` 이고 PostgreSQL 일 때만 쓴다.

템플릿 이름에 스키마를 정하는 파일의 해시가 들어 있어 낡은 템플릿은 이름이 달라 쓰이지 않는다.
템플릿은 복제만 되고 시험은 거기에 쓰지 않는다(`--reuse-db` 가 아니다).
CI 는 `tools/pgtpl.sh` 가 지난 덤프를 되살리고 main 에서만 새 덤프를 저장한다.

MySQL 은 `tools/mytpl.sh` 가 덤프를 시험 DB 이름에 바로 싣고, 그 DB 를 그대로 쓴다(keepdb). 덤프는
migrate 직후(시험이 자료를 건드리기 전)에 남긴다. 로컬 6.5초 → 0.8초.

`python -m tests.db_template` 은 해시를 찍는다(CI 의 캐시 키). `build` 를 붙이면 덤프가 없을 때
pytest 보다 먼저 다른 프로세스에서 시험 DB(PostgreSQL 은 템플릿)를 만든다.
"""

from __future__ import annotations

import ast
import hashlib
import os
import subprocess
import sys
from collections.abc import Iterable
from pathlib import Path
from typing import Any

import django

ROOT = Path(__file__).resolve().parents[1]  # django/
PREFIX = "kit_tpl_"

# 앱 폴더 아래에서 스키마와 post_migrate 가 심는 행을 정하는 파일.
# `perm` 은 post_migrate 로 역할을 맞춘다.
_GLOBS = (
    "**/migrations/*.py",
    "**/models.py",
    "**/models/*.py",
    "**/apps.py",
    "**/perm/*.py",
    "**/settings*.py",
)
_APP_ROOTS = ("src/sandcorp_kit", "example", "tests/kit_testapp")
_EXTRA = ("tests/settings.py", "tests/db_template.py", "uv.lock")
_SKIPPED = frozenset({"web", "node_modules", "__pycache__", ".venv"})


def _imported_by(migration: Path, root: Path) -> list[Path]:
    """자료 마이그레이션이 부르는 이 저장소의 모듈 — 그 코드가 바뀌면 심는 행도 바뀔 수 있다."""
    found: list[Path] = []
    tree = ast.parse(migration.read_bytes())
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            names = [node.module, *(f"{node.module}.{alias.name}" for alias in node.names)]
        else:
            continue
        for name in names:
            if name.split(".")[0] != "sandcorp_kit":
                continue
            path = root / "src" / Path(*name.split("."))
            found.extend(p for p in (path.with_suffix(".py"), path / "__init__.py") if p.is_file())
    return found


def schema_files(root: Path = ROOT) -> list[Path]:
    found: set[Path] = {root / name for name in _EXTRA if (root / name).is_file()}
    for app_root in _APP_ROOTS:
        base = root / app_root
        for pattern in _GLOBS:
            found.update(
                p
                for p in base.glob(pattern)
                if p.is_file() and not _SKIPPED.intersection(p.relative_to(base).parts)
            )
    for path in [p for p in found if p.parent.name == "migrations"]:
        found.update(_imported_by(path, root))
    return sorted(found)


def fingerprint(files: Iterable[Path] | None = None, root: Path = ROOT) -> str:
    digest = hashlib.sha256()
    for path in schema_files(root) if files is None else files:
        digest.update(path.relative_to(root).as_posix().encode())
        digest.update(b"\0")
        digest.update(path.read_bytes())
        digest.update(b"\0")
    return digest.hexdigest()[:16]


def template_name() -> str:
    return PREFIX + fingerprint()


def _exists(connection: Any, name: str) -> bool:
    with connection._nodb_cursor() as cursor:
        cursor.execute("SELECT 1 FROM pg_database WHERE datname = %s", [name])
        return cursor.fetchone() is not None


def _create(connection: Any, name: str | None, **kwargs: Any) -> None:
    """Django 의 보통 길(CREATE → migrate)을 한 번 돌고 연결 설정을 되돌린다."""
    from django.conf import settings

    test = connection.settings_dict["TEST"]
    original, original_test = connection.settings_dict["NAME"], test.get("NAME")
    test["NAME"] = name or original_test
    # 5.2 는 기본이 직렬화라 끄고, 6.0 부터는 기본이 안 하며 인자를 주면 폐기 경고(=오류)다.
    if django.VERSION < (6, 0):
        kwargs["serialize"] = False
    try:
        connection.creation.create_test_db(verbosity=0, **kwargs)
    finally:
        connection.close()
        connection.settings_dict["NAME"] = settings.DATABASES[connection.alias]["NAME"] = original
        test["NAME"] = original_test


def use_mysql(connection: Any) -> None:
    """시험 DB 가 이미 있으면(덤프에서 실렸다) 그대로 두고, 없으면 만들어 덤프를 남긴다. 부르는
    쪽은 pytest 가 이 DB 를 지우고 다시 만들지 않게 keepdb 를 켠다."""
    name = connection.creation._get_test_db_name()
    with connection._nodb_cursor() as cursor:
        cursor.execute("SELECT 1 FROM information_schema.schemata WHERE schema_name = %s", [name])
        if cursor.fetchone() is not None:
            return
    _create(connection, None, keepdb=True)
    folder = os.environ.get("KIT_TEST_DB_DUMP_DIR")
    if folder:
        script = str(ROOT.parent / "tools" / "mytpl.sh")
        container = os.environ["KIT_TEST_DB_CONTAINER"]
        subprocess.run(["bash", script, "save", container, folder, name], check=False)


def _build(connection: Any, name: str) -> None:
    """템플릿 이름으로 한 번 만든다. 다 된 뒤에 이름을 바꿔 중간에 실패한 반쪽 DB 가 템플릿 이름을
    갖지 않게 한다."""
    building = f"{name}_new"
    quote = connection.ops.quote_name
    _create(connection, building, autoclobber=True)
    with connection._nodb_cursor() as cursor:
        cursor.execute(f"ALTER DATABASE {quote(building)} RENAME TO {quote(name)}")


def use(connection: Any) -> None:
    """시험 DB 를 템플릿에서 만들게 한다. 템플릿이 없으면 먼저 만든다."""
    name = template_name()
    if not _exists(connection, name):
        _build(connection, name)
    connection.settings_dict["TEST"]["TEMPLATE"] = name


def build_ahead() -> None:
    """pytest 밖에서 `use`·`use_mysql` 을 부른다. 경로·설정은 pytest 설정과 같다."""
    sys.path.insert(0, str(ROOT / "example"))
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "tests.settings")
    django.setup()
    from django.db import connection

    {"postgresql": use, "mysql": use_mysql}[connection.vendor](connection)


if __name__ == "__main__":
    if sys.argv[1:] == ["build"]:
        build_ahead()
    else:
        print(fingerprint())
