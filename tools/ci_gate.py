"""PR 검사(`.github/workflows/pr-check.yml`)의 계획과 판정.

    python3 tools/ci_gate.py plan < 바뀐-파일-목록       # $GITHUB_OUTPUT 에 계획을 쓴다
    python3 tools/ci_gate.py verdict --mode <docs|light|full> --selected <잡,…> <잡>=<결과>…

계획(`plan`, 환경변수 `EVENT_NAME`·`DRAFT`):
  docs   바뀐 경로가 전부 문서(`DOC_PATTERNS` 에서 `NOT_DOCS` 를 뺀 것)인 PR. 계획 잡만 돌고
         무거운 잡은 모두 건너뛴다. 초안 여부와 상관없다. 시험이 읽는 문서(`DOC_CHECKS`)가
         들어 있으면 그 문서의 가벼운 잡(design-contract)도 돈다.
  full   그 밖의 초안 아닌 PR(opened·reopened·ready_for_review·synchronize), `main` push,
         workflow_dispatch. 지원 행렬 전체와 web·vendor 를 돌린다.
  light  초안 PR. PostgreSQL 16·MySQL 8.4 칸·`extras none`·`ui`·`nodb` 만, 그리고 바뀐 경로가 걸린
         web(데모 웹 Playwright)·vendor(납품 묶음).

DB 칸(`scope`): PostgreSQL·MySQL 칸은 DB 에 닿는 시험만 돈다(`pytest --kit-scope db`, 표시로 수집
  때 가른다). DB 에 닿지 않는 시험은 DB 칸이 아니라 `nodb` 잡(SQLite 메모리, 서비스 없음)에서 한 번
  돈다(`--kit-scope nodb`). 초안에서도 돈다.

바뀐 모듈만(`select_tests`, PR 의 모든 모드에서 Django 시험 칸에 걸린다):
  바뀐 파일이 `django/src/sandcorp_kit/<모듈>/**`·`django/tests/<모듈>/**`·문서뿐이면 그 모듈과
  그 모듈을 (거쳐서) 쓰는 모듈의 시험 폴더, 그리고 `tests/shared` 만 돈다(`pytest_args` 출력).
  코어(마이그레이션 포함)·`tests/shared`·`kit_testapp`·conftest·설정·워크플로 같은 경로가 하나라도
  있거나, 걸린 모듈이 전체의 절반을 넘거나, PR 이 아닌 사건(main push·수동 실행)이면 인자가 비고
  전체(`testpaths`, 데모 시나리오 포함)가 돈다. 모듈 그래프는 코드의 import 에서 뽑는다
  (`module_graph`) — 손으로 적은 표가 없다.
  데모 시나리오(`django/example/tests/test_*.py`)도 같은 표로 고른다(`example_graph`): 시험 파일이
  import 로 닿는 키트 모듈(example 앱 코드·`tests/` 도우미 import 를 따라가고, 문자열로 부르는
  관리 명령 `demo_seed` 도 그 파일을 거친다. 설정·URL 인 `config` 는 모든 모듈을 늘어놓아 따라가지
  않고, 코어는 바닥 층이라 세지 않는다)이 걸린 모듈에 들면 그 파일이 같이 돈다.
  example 앱 코드·설정·시험 파일(`django/example/`, 프런트 `web/` 는 빼고)이 바뀌면 example/tests
  전체와, 키트 시험 중 example 앱을 import 하는 파일(`tests_graph`, 폴더로 이미 도는 것은 뺀다)이
  같이 돈다. 그 파일은 example 앱을 거쳐 닿는 모듈이 걸릴 때도 돈다. 권한 이름 같은 점 찍힌 문자열
  (`"booking.read"`)은 두 마디 이상 실제 파일로 풀릴 때만 센다.

판정(`verdict`, 필수 검사 `pr-check`):
  full   모든 잡이 success. 건너뜀(skipped)도 실패.
  docs   계획에 든 잡(plan, 고른 design-contract)은 success, 나머지는 success 또는 skipped.
  light  계획에 든 잡은 success, 들지 않은 잡은 success 또는 skipped.

러너 기본 python3(3.12)로 돈다. 표준 라이브러리만 쓴다.
"""

from __future__ import annotations

import argparse
import ast
import functools
import json
import os
import re
import sys
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from fnmatch import fnmatchcase
from pathlib import Path
from typing import Literal, NamedTuple

Mode = Literal["docs", "light", "full"]

# DB 시험 이미지는 Docker Hub 대신 미러에서 digest 로 받는다(판을 올릴 때 digest 도 같이,
# `docker buildx imagetools inspect <태그>`).
_DIGESTS = {
    "postgres:15": "868b5ee219026c0f34c99d696d4494ccb3705cf1a18bed1e0b9de64d9c011ccd",
    "postgres:16": "ce81150802644ddfac1db4da9e63be6f2a3818aa6ee98a7a28838aeea65dc37a",
    "postgres:17": "97fb53376be3e4fb1a8a61421daa69dcc3bf2fa39bda3259f5245f9a455af1a9",
    "mysql:8.0": "7dcddc01f13bab2f15cde676d44d01f61fc9f99fe7785e86196dfc07d358ae2b",
    "mysql:8.4": "dda33f32f0a2dce4cdbf3ffc3ea4db2a99d8f3fa4f22ad41986995f5b9fa46e5",
}


def _image(ref: str) -> str:
    return f"mirror.gcr.io/library/{ref}@sha256:{_DIGESTS[ref]}"


# 지원 행렬(설계 명세 §3). light 는 각 표에서 light=True 인 칸만.
POSTGRES = (
    {
        "python": "3.12",
        "django": "5.2",
        "group": "django52",
        "db": "15",
        "image": _image("postgres:15"),
        "scope": "db",
        "light": False,
    },
    {
        "python": "3.13",
        "django": "6.0",
        "group": "django60",
        "db": "16",
        "image": _image("postgres:16"),
        "scope": "db",
        "light": True,
    },
    {
        "python": "3.14",
        "django": "6.1",
        "group": "django61",
        "db": "17",
        "image": _image("postgres:17"),
        "scope": "db",
        "light": False,
    },
)
MYSQL = (
    {
        "python": "3.13",
        "django": "5.2",
        "group": "django52",
        "db": "8.0",
        "image": _image("mysql:8.0"),
        "scope": "db",
        "light": False,
    },
    {
        "python": "3.14",
        "django": "6.1",
        "group": "django61",
        "db": "8.4",
        "image": _image("mysql:8.4"),
        "scope": "db",
        "light": True,
    },
)
EXTRAS = (
    {"combo": "none", "extras": "", "light": True},
    {"combo": "auth", "extras": "--extra auth", "light": False},
    {"combo": "mcp", "extras": "--extra mcp", "light": False},
    {"combo": "auth+mcp", "extras": "--extra auth --extra mcp", "light": False},
    {"combo": "documents", "extras": "--extra documents", "light": False},
    {"combo": "privacy", "extras": "--extra privacy", "light": False},
    {"combo": "ninja", "extras": "--extra ninja --extra sheets --extra auth", "light": False},
)

ALWAYS = ("plan", "postgres", "mysql", "extras", "ui", "nodb")
PATH_JOBS: Mapping[str, tuple[str, ...]] = {
    # 시각 기준선은 ui/visual/baseline 에 있다(django/example/web/playwright.config.ts).
    "web": ("ui/**", "django/example/web/**"),
    "vendor": (
        "tools/vendor/**",
        "tools/kit_vendor.py",
        "tools/kit-vendor",
        "tools/vendor-check.sh",
        "pyproject.toml",
        "**/pyproject.toml",
        "uv.lock",
        "**/uv.lock",
        "package.json",
        "**/package.json",
        "package-lock.json",
        "**/package-lock.json",
        "pnpm-lock.yaml",
        "**/pnpm-lock.yaml",
        ".github/workflows/**",
    ),
    # 운영 묶음(K32): 이미지를 만들어 올리고 점검·백업·복원·알림까지.
    "ops": (
        "ops/**",
        "django/src/sandcorp_kit/core/deploy.py",
        "django/src/sandcorp_kit/core/watchdog.py",
        "django/src/sandcorp_kit/core/management/commands/kit_check.py",
        "django/src/sandcorp_kit/core/management/commands/kit_watchdog.py",
        "django/example/config/**",
        "tools/vendor/**",
        "tools/kit_vendor.py",
        ".github/workflows/**",
    ),
    # 공개 데모(앱·화면 이미지를 짓고 compose 로 올려 web/e2e-public 한 번):
    # 이미지·compose·배포 스크립트, 데모 앱의 화면·공개 모드·시드·설정.
    "demo": (
        "ops/django/**",
        "django/example/web/**",
        "django/example/public/**",
        "django/example/booking/management/**",
        "django/example/config/**",
        "tools/vendor/**",
        "tools/kit_vendor.py",
        ".github/workflows/**",
    ),
}
# 문서이지만 시험이 읽는 것: 이 문서만(다른 문서와 함께) 바뀐 PR 은 docs 모드에서 그 잡 하나만 돈다.
# 대괄호: 납품 묶음의 내부 이름 검사가 글자 그대로를 거른다. full 에서도 이 잡은 돈다(읽는 시험이
# 무거운 칸에도 있어 겹치지만, 건너뜀 허용 규칙을 따로 두지 않으려고 그대로 돌린다).
DOC_CHECKS: Mapping[str, str] = {"docs/[d]esign.md": "design-contract"}
JOBS = (*ALWAYS, *PATH_JOBS, *DOC_CHECKS.values())

# 「문서」: 이 경로만 바뀐 PR 은 무거운 잡을 건너뛴다. 시험·검사·빌드·납품 묶음이 읽는 문서는
# 문서가 아니다 — 바뀌면 full (읽는 곳: design.md §9 ← test_kit_vendor, spec/ ← test_core_events·
# test_core_error_contract·벡터·납품 묶음, 루트 README·tools/vendor/*.md·CHANGELOG·LICENSE
# ← kit_vendor).
DOC_PATTERNS = ("docs/**", "*.md")
NOT_DOCS = (
    "README.md",
    "spec/**",
    "tools/**",
    "ops/**",
    "ui/**",
    "django/**",
    ".github/**",
)


ROOT = Path(__file__).resolve().parent.parent
PACKAGE = "sandcorp_kit"
SRC = "django/src/sandcorp_kit"
TESTS = "django/tests"
DJANGO = "django"
EXAMPLE_TESTS = "example/tests"  # django/ 기준(pytest 가 도는 자리)
EXAMPLE_APP = "django/example/"  # 데모 앱 코드·설정·시험 전체
EXAMPLE_WEB = "django/example/web/"  # 데모 프런트(npm). pytest 와 상관없어 따로 본다
# pytest 의 `pythonpath = ["example", "."]` — 시험이 `booking.models`·`tests.people` 로 부르는 자리.
_LOCAL_ROOTS = ("django/example", "django")
# 시험이 닿아도 따라가지 않는 곳: 설정·URL 은 모든 모듈을 늘어놓아 모든 시험을 걸어 버린다. 이 곳이
# 바뀌면 `select_tests` 가 전체를 고른다(tests 밖의 example 경로).
_UNTRACED = ("config",)
# 바뀌면 모든 모듈이 흔들리는 모듈 — 이 모듈만 바뀌어도 전체.
UNIVERSAL = "core"
CHANGELOG = "django/CHANGELOG.md"
SHARED = "shared"  # 여러 모듈에 걸친 시험·설정·명세 벡터·저장소 검사. 늘 돈다.
_MODULE_PATH = re.compile(
    rf"^(?:{re.escape(SRC)}|{re.escape(TESTS)})/(?P<mod>[a-z][a-z0-9_]*)/(?P<rest>.+)$"
)
_DOTTED = re.compile(rf"{PACKAGE}(?:\.[A-Za-z_][A-Za-z0-9_]*)+")


def _package_module(dotted: str) -> str | None:
    head, _, rest = dotted.partition(".")
    return rest.split(".")[0] if head == PACKAGE and rest else None


def _imports(tree: ast.AST, package: tuple[str, ...]) -> Iterable[str]:
    """한 파일이 닿는 키트 모듈 이름들. `package` 는 파일이 든 패키지 경로(`sandcorp_kit` 아래)."""
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if (m := _package_module(alias.name)) is not None:
                    yield m
        elif isinstance(node, ast.ImportFrom):
            if node.level == 0:
                base = tuple((node.module or "").split(".")) if node.module else ()
                if base[:1] != (PACKAGE,):
                    continue
                base = base[1:]
            else:
                keep = len(package) - (node.level - 1)
                if keep < 0:
                    continue
                base = (*package[:keep], *((node.module or "").split(".") if node.module else ()))
            if base:
                yield base[0]
            else:  # `from sandcorp_kit import auth` — 이름이 모듈이다
                yield from (a.name for a in node.names)
        elif (
            isinstance(node, ast.Constant)
            and isinstance(node.value, str)
            # import_string 에 넘기는 점 찍힌 경로 문자열(문장·설명은 걸리지 않는다)
            and _DOTTED.fullmatch(node.value)
            and (m := _package_module(node.value)) is not None
        ):
            yield m


def _stamp(path: Path) -> tuple[str, int, int]:
    st = path.stat()
    return (str(path), st.st_mtime_ns, st.st_size)


@functools.cache
def _kit_imports(stamp: tuple[str, int, int], package: tuple[str, ...]) -> frozenset[str]:
    """`_imports` 의 결과를 파일(경로·수정 시각·크기)마다 한 번만 만든다."""
    path = Path(stamp[0])
    return frozenset(
        _imports(ast.parse(path.read_text(encoding="utf-8"), filename=stamp[0]), package)
    )


@functools.cache
def _scan(
    stamp: tuple[str, int, int], package: tuple[str, ...]
) -> tuple[frozenset[str], frozenset[str], frozenset[str]]:
    """한 파일이 닿는 import 이름들, 점 찍힌 문자열들, 문자열 상수 전부(관리 명령 이름 찾기용)."""
    path = Path(stamp[0])
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=stamp[0])
    strings = {
        n.value for n in ast.walk(tree) if isinstance(n, ast.Constant) and isinstance(n.value, str)
    }
    imported: set[str] = set()
    dotted: set[str] = set()
    for name, from_string in _dotted_names(tree, package):
        (dotted if from_string else imported).add(name)
    return frozenset(imported), frozenset(dotted), frozenset(strings)


_MIGRATION_LABEL = re.compile(r"""["']kit_([a-z][a-z0-9_]*)["']""")


@functools.cache
def _migration_labels(stamp: tuple[str, int, int]) -> frozenset[str]:
    """마이그레이션 파일이 앱 라벨(`kit_<모듈>`)로 가리키는 모듈 이름들."""
    text = Path(stamp[0]).read_text(encoding="utf-8")
    return frozenset(_MIGRATION_LABEL.findall(text))


def module_graph(root: Path = ROOT) -> dict[str, frozenset[str]]:
    """모듈(`django/src/sandcorp_kit/<모듈>/`)마다 그 모듈이 쓰는 다른 모듈. import 에서 뽑는다."""
    base = root / SRC
    modules = sorted(
        p.name for p in base.iterdir() if p.is_dir() and not p.name.startswith(("_", "."))
    )
    uses: dict[str, set[str]] = {m: set() for m in modules}
    for module in modules:
        for path in sorted((base / module).rglob("*.py")):
            rel = path.relative_to(base)
            uses[module].update(_kit_imports(_stamp(path), rel.parts[:-1]))
            if "migrations" in rel.parts:  # 마이그레이션 의존 `("kit_<모듈>", …)` 도 쓰는 관계
                uses[module].update(_migration_labels(_stamp(path)))
        uses[module] &= set(modules)
        uses[module].discard(module)
    return {m: frozenset(v) for m, v in uses.items()}


_DOTTED_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)+")


def _dotted_names(tree: ast.AST, package: tuple[str, ...]) -> Iterable[tuple[str, bool]]:
    """한 파일이 닿는 점 찍힌 이름들(절대)과 문자열에서 왔는지. 상대 import 는 `package` 로 풀고,
    `from a import b` 는 `a` 와 `a.b`(b 가 하위 모듈일 수 있다) 를 둘 다 낸다. import_string 에
    넘기는 문자열도 센다."""
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield alias.name, False
        elif isinstance(node, ast.ImportFrom):
            if node.level == 0:
                base = tuple((node.module or "").split(".")) if node.module else ()
            else:
                keep = len(package) - (node.level - 1)
                if keep < 0:
                    continue
                base = (*package[:keep], *((node.module or "").split(".") if node.module else ()))
            if base:
                yield ".".join(base), False
            for alias in node.names:
                yield ".".join((*base, alias.name)), False
        elif (
            isinstance(node, ast.Constant)
            and isinstance(node.value, str)
            and _DOTTED_NAME.fullmatch(node.value)
        ):
            yield node.value, True


def _local_file(root: Path, parts: tuple[str, ...]) -> Path | None:
    """`booking.notify` → `…/example/booking/notify.py`, 패키지면 `__init__.py`. 없으면 None."""
    if parts[0] in _UNTRACED:
        return None
    for base in _LOCAL_ROOTS:
        stem = root.joinpath(base, *parts)
        if stem.with_suffix(".py").is_file():
            return stem.with_suffix(".py")
        if (stem / "__init__.py").is_file():
            return stem / "__init__.py"
    return None


def _commands(root: Path) -> dict[str, Path]:
    """example 앱의 관리 명령(`call_command("demo_seed")` 로 부르는 것): 이름 → 파일."""
    found = (root / "django/example").glob("*/management/commands/[a-z]*.py")
    return {p.stem: p for p in sorted(found)}


def _file_package(root: Path, path: Path) -> tuple[str, ...]:
    for base in _LOCAL_ROOTS:
        try:
            return path.relative_to(root / base).parts[:-1]
        except ValueError:
            continue
    return ()


def _find(
    root: Path, parts: tuple[str, ...], files: dict[tuple[str, ...], Path | None]
) -> Path | None:
    if parts not in files:  # 같은 이름은 한 번만 찾는다
        files[parts] = _local_file(root, parts)
    return files[parts]


class Reach(NamedTuple):
    kit: frozenset[str]  # 닿는 키트 모듈(코어는 뺀다)
    example: bool  # example 앱 코드(`django/example/` 아래, 시험 파일 제외)에 닿는가


def _reach(root: Path, start: Path, files: dict[tuple[str, ...], Path | None]) -> Reach:
    """`start` 시험 파일이 (example 앱 코드·시험 도우미를 거쳐) 닿는 키트 모듈과 example 앱 여부."""
    kit: set[str] = set()
    app = root / DJANGO / "example"
    seen = {start}
    queue = [start]
    commands = _commands(root)
    while queue:
        path = queue.pop()
        imported, dotted_strings, strings = _scan(_stamp(path), _file_package(root, path))
        for text in strings & commands.keys():  # 문자열로 부르는 관리 명령은 그 파일을 거쳐 간다
            if commands[text] not in seen:
                seen.add(commands[text])
                queue.append(commands[text])
        for dotted in sorted(imported | dotted_strings):
            parts = tuple(dotted.split("."))
            if parts[0] == PACKAGE:
                if len(parts) > 1:
                    kit.add(parts[1])
                continue
            hits = [_find(root, parts[:n], files) for n in range(1, len(parts) + 1)]
            # `"booking.read"` 같은 권한 이름·설명은 패키지 이름만 닮았다: 문자열은 적어도 두 마디가
            # 실제 파일로 풀릴 때만 센다(`"booking.models.Course"`)
            if dotted in dotted_strings and dotted not in imported and not any(hits[1:]):
                continue
            for target in hits:  # 앞쪽 패키지(`booking/__init__.py`)도 닿는다
                if target is not None and target not in seen:
                    seen.add(target)
                    queue.append(target)
    example = any(found.is_relative_to(app) for found in seen - {start})  # 관리 명령도 포함
    return Reach(frozenset(kit - {UNIVERSAL}), example)


def example_graph(root: Path = ROOT) -> dict[str, frozenset[str]]:
    """데모 시나리오 시험 파일(`django/example/tests/*.py`)마다 그 파일이 닿는 키트 모듈."""
    base = root / DJANGO / EXAMPLE_TESTS
    if not base.is_dir():
        return {}
    files: dict[tuple[str, ...], Path | None] = {}
    return {
        f"{EXAMPLE_TESTS}/{p.name}": _reach(root, p, files).kit
        for p in sorted(base.glob("test_*.py"))
    }


def tests_graph(root: Path = ROOT) -> dict[str, frozenset[str]]:
    """키트 시험 파일(`django/tests/<모듈>/test_*.py`) 가운데 example 앱 코드에 닿는 것마다, 그
    파일이 (example 앱을 거쳐서도) 닿는 키트 모듈. example 앱에 닿지 않는 파일은 싣지 않는다."""
    base = root / TESTS
    if not base.is_dir():
        return {}
    files: dict[tuple[str, ...], Path | None] = {}
    out: dict[str, frozenset[str]] = {}
    for path in sorted(base.glob("*/test_*.py")):
        if path.parent.name == SHARED:  # 공용 시험은 늘 돈다
            continue
        reach = _reach(root, path, files)
        if reach.example:
            out[path.relative_to(root / DJANGO).as_posix()] = reach.kit
    return out


def dependents(graph: Mapping[str, frozenset[str]], changed: Iterable[str]) -> frozenset[str]:
    """바뀐 모듈과 그것을 (거쳐서) 쓰는 모듈 전부.

    코어는 바닥 층이라 쓰는 쪽으로 더 넘기지 않는다 — 코어 시험은 돌지만 코어를 쓰는 모든 모듈로
    번지지는 않는다(코어가 거의 모든 모듈을 쓰니 그러면 무엇이 바뀌어도 전체가 된다). 코어와 맞닿는
    계약은 코어 시험이 본다.
    """
    out = set(changed)
    queue = list(out)
    while queue:
        used = queue.pop()
        for module, uses in graph.items():
            if used in uses and module not in out:
                out.add(module)
                if module != UNIVERSAL:
                    queue.append(module)
    return frozenset(out)


def select_tests(changed: Iterable[str], root: Path = ROOT) -> tuple[str, ...]:
    """pytest 에 넘길 시험 폴더. 비면 전체(`testpaths`)."""
    modules: set[str] = set()
    example = False  # example 앱 코드·설정이 바뀌었다
    for path in changed:
        if is_doc(path):
            continue
        if path == CHANGELOG:  # 시험이 읽지 않는다(납품 묶음은 PATH_JOBS 가 따로 본다)
            continue
        if path.startswith(EXAMPLE_APP) and not path.startswith(EXAMPLE_WEB):
            example = True
            continue
        hit = _MODULE_PATH.match(path)
        if hit is None or hit["mod"] == UNIVERSAL or hit["mod"] == SHARED:
            return ()
        modules.add(hit["mod"])
    graph = module_graph(root)
    if not (modules or example) or not modules <= graph.keys():
        return ()
    chosen = dependents(graph, modules)
    if len(chosen) * 2 > len(
        graph
    ):  # 절반을 넘게 걸리면 고르는 이득이 없다 — 데모 시나리오까지 전체
        return ()
    folders = [f"tests/{m}" for m in sorted(chosen) if (root / TESTS / m).is_dir()]
    # 폴더로 이미 도는 것을 뺀, example 앱 코드에 닿는 키트 시험 파일: example 이 바뀌었거나,
    # 그 파일이 example 앱을 거쳐 닿는 모듈이 걸렸을 때
    files = [
        f
        for f, uses in tests_graph(root).items()
        if (example or uses & chosen) and f.split("/")[1] not in chosen
    ]
    if example:  # 데모 시나리오는 통째로
        scenarios = [EXAMPLE_TESTS]
    else:
        scenarios = [f for f, uses in example_graph(root).items() if uses & chosen]
    return (*folders, *files, *scenarios, f"tests/{SHARED}")


@dataclass(frozen=True)
class Plan:
    mode: Mode
    selected: tuple[str, ...]
    tests: tuple[str, ...] = ()  # pytest 인자. 비면 전체

    def outputs(self) -> dict[str, str]:
        def cells(table: Sequence[Mapping[str, object]]) -> str:
            rows = [
                {k: v for k, v in row.items() if k != "light"}
                for row in table
                if self.mode == "full" or (self.mode == "light" and row["light"])
            ]
            return json.dumps(rows, separators=(",", ":"))

        out = {
            "mode": self.mode,
            "selected": ",".join(self.selected),
            "postgres": cells(POSTGRES),
            "mysql": cells(MYSQL),
            "extras": cells(EXTRAS),
            "pytest_args": " ".join(self.tests),
        }
        out.update(
            {job: str(job in self.selected).lower() for job in (*PATH_JOBS, *DOC_CHECKS.values())}
        )
        return out


def _matches(path: str, patterns: Iterable[str]) -> bool:
    # fnmatch 의 `*` 는 `/` 도 넘는다. `a/**` 는 a 아래 전부, `**/x` 는 어느 깊이의 x.
    return any(fnmatchcase(path, p) for p in patterns)


def is_doc(path: str) -> bool:
    return _matches(path, DOC_PATTERNS) and not _matches(path, NOT_DOCS)


def doc_checks(paths: Iterable[str]) -> tuple[str, ...]:
    hit = (job for p in paths for pat, job in DOC_CHECKS.items() if _matches(p, (pat,)))
    return tuple(dict.fromkeys(hit))


def plan(event: str, draft: bool, changed: Iterable[str], root: Path = ROOT) -> Plan:
    if event != "pull_request":
        return Plan("full", JOBS)
    paths = [p.strip() for p in changed if p.strip()]
    if paths and all(is_doc(p) for p in paths):
        return Plan("docs", ("plan", *doc_checks(paths)))
    tests = select_tests(paths, root)
    if not draft:
        return Plan("full", JOBS, tests)
    hit = tuple(job for job, pats in PATH_JOBS.items() if any(_matches(p, pats) for p in paths))
    return Plan("light", (*ALWAYS, *hit), tests)


def verdict(mode: Mode, selected: Iterable[str], results: Mapping[str, str]) -> list[str]:
    """실패 사유 목록. 비면 초록."""
    chosen = set(selected)
    errors = [f"{job}: 결과 없음" for job in JOBS if job not in results]
    for job, result in results.items():
        if result == "success":
            continue
        if mode != "full" and job not in chosen and result == "skipped":
            continue
        errors.append(f"{job}: {result}")
    if mode == "full":
        errors += [f"{job}: 계획에 없음" for job in JOBS if job not in chosen]
    return errors


def _main(argv: Sequence[str]) -> int:
    parser = argparse.ArgumentParser(prog="ci_gate")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("plan")
    v = sub.add_parser("verdict")
    v.add_argument("--mode", choices=["docs", "light", "full"], required=True)
    v.add_argument("--selected", required=True)
    v.add_argument("results", nargs="*", metavar="잡=결과")
    args = parser.parse_args(argv)

    if args.cmd == "plan":
        draft = os.environ.get("DRAFT", "") == "true"
        p = plan(os.environ.get("EVENT_NAME", ""), draft, sys.stdin.read().splitlines())
        lines = [f"{k}={v}" for k, v in p.outputs().items()]
        print("\n".join(lines))
        target = os.environ.get("GITHUB_OUTPUT")
        if target:
            with open(target, "a", encoding="utf-8") as f:
                f.write("\n".join(lines) + "\n")
        return 0

    mode: Mode = args.mode
    results = dict(item.split("=", 1) for item in args.results)
    selected = [s for s in args.selected.split(",") if s]
    errors = verdict(mode, selected, results)
    for e in errors:
        print(f"::error::{e}")
    print(f"{mode}: {'초록' if not errors else '실패'}")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(_main(sys.argv[1:]))
