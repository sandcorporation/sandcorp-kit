"""PR 검사(`.github/workflows/pr-check.yml`)의 계획과 판정.

    python3 tools/ci_gate.py plan < 바뀐-파일-목록       # $GITHUB_OUTPUT 에 계획을 쓴다
    python3 tools/ci_gate.py verdict --mode <docs|light|full> --selected <잡,…> <잡>=<결과>…

계획(`plan`, 환경변수 `EVENT_NAME`·`DRAFT`):
  docs   바뀐 경로가 전부 문서(`DOC_PATTERNS` 에서 `NOT_DOCS` 를 뺀 것)인 PR. 계획 잡만 돌고
         무거운 잡은 모두 건너뛴다. 초안 여부와 상관없다. 시험이 읽는 문서(`DOC_CHECKS`)가
         들어 있으면 그 문서의 가벼운 잡(design-contract)도 돈다.
  full   그 밖의 초안 아닌 PR(opened·reopened·ready_for_review·synchronize), `main` push,
         workflow_dispatch. 지원 행렬 전체와 web·vendor 를 돌린다.
  light  초안 PR. PostgreSQL 16 칸·MySQL 8.4 칸·`extras none`·`ui` 만, 그리고 바뀐 경로가 걸린
         web(데모 웹 Playwright)·vendor(납품 묶음).

바뀐 모듈만(`select_tests`, PR 의 모든 모드에서 Django 시험 칸에 걸린다):
  바뀐 파일이 `django/src/sandcorp_kit/<모듈>/**`·`django/tests/<모듈>/**`·문서뿐이면 그 모듈과
  그 모듈을 (거쳐서) 쓰는 모듈의 시험 폴더, 그리고 `tests/shared` 만 돈다(`pytest_args` 출력).
  코어·마이그레이션·`tests/shared`·`kit_testapp`·conftest·설정·워크플로 같은 그 밖의 경로가 하나라도
  있거나, 걸린 모듈이 전체의 절반을 넘거나, PR 이 아닌 사건(main push·수동 실행)이면 인자가 비고
  전체(`testpaths`, 데모 시나리오 포함)가 돈다. 모듈 그래프는 코드의 import 에서 뽑는다
  (`module_graph`) — 손으로 적은 표가 없다.

판정(`verdict`, 필수 검사 `pr-check`):
  full   모든 잡이 success. 건너뜀(skipped)도 실패.
  docs   계획에 든 잡(plan, 고른 design-contract)은 success, 나머지는 success 또는 skipped.
  light  계획에 든 잡은 success, 들지 않은 잡은 success 또는 skipped.

러너 기본 python3(3.12)로 돈다. 표준 라이브러리만 쓴다.
"""

from __future__ import annotations

import argparse
import ast
import json
import os
import re
import sys
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from fnmatch import fnmatchcase
from pathlib import Path
from typing import Literal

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
        "light": False,
    },
    {
        "python": "3.13",
        "django": "6.0",
        "group": "django60",
        "db": "16",
        "image": _image("postgres:16"),
        "light": True,
    },
    {
        "python": "3.14",
        "django": "6.1",
        "group": "django61",
        "db": "17",
        "image": _image("postgres:17"),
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
        "light": False,
    },
    {
        "python": "3.14",
        "django": "6.1",
        "group": "django61",
        "db": "8.4",
        "image": _image("mysql:8.4"),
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
)

ALWAYS = ("plan", "postgres", "mysql", "extras", "ui")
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
# 바뀌면 모든 모듈이 흔들리는 모듈 — 이 모듈만 바뀌어도 전체.
UNIVERSAL = "core"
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
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            uses[module].update(_imports(tree, rel.parts[:-1]))
        uses[module] &= set(modules)
        uses[module].discard(module)
    return {m: frozenset(v) for m, v in uses.items()}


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
    for path in changed:
        if is_doc(path):
            continue
        hit = _MODULE_PATH.match(path)
        if hit is None or hit["mod"] == UNIVERSAL or hit["mod"] == SHARED:
            return ()
        if path.startswith(SRC) and (
            hit["rest"].startswith("migrations/") or "/migrations/" in hit["rest"]
        ):
            return ()
        modules.add(hit["mod"])
    graph = module_graph(root)
    if not modules or not modules <= graph.keys():
        return ()
    chosen = dependents(graph, modules)
    if len(chosen) * 2 > len(
        graph
    ):  # 절반을 넘게 걸리면 고르는 이득이 없다 — 데모 시나리오까지 전체
        return ()
    folders = [f"tests/{m}" for m in sorted(chosen) if (root / TESTS / m).is_dir()]
    return (*folders, f"tests/{SHARED}")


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
