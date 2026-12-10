"""납품 묶음 — 고객 저장소 `vendor/` 에 키트 산출물을 넣고 검사한다(spec/vendor.md).

    kit-vendor build <고객 저장소> [--with-deps --python-project P --npm-project N]
    kit-vendor check <고객 저장소> [--python-project P --npm-project N]
    kit-vendor demo <빈 폴더> [--with-deps]

규약은 `spec/vendor.md`. 내부 이름 검사의 추가 패턴(실제 호스트 등 저장소에 적지 않는 것)은
`--deny-file`(또는 환경변수 `KIT_VENDOR_DENY_FILE`)로 준다 — 한 줄에 정규식 하나.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import tomllib
import zipfile
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TEMPLATES = ROOT / "tools" / "vendor"

# `ui/dist` 를 이미 받아 두었으면 `reuse` — 워크플로가 `ui/` 내용 해시 키 캐시가 적중했을 때만 준다.
UI_DIST_ENV = "KIT_VENDOR_UI_DIST"
# 묶음에 넣을 제3자 의존성(휠하우스·npm 캐시)을 받아 둘 폴더 — 고객 잠금(`uv.lock`·
# `package-lock.json`) 해시가 같으면 다시 받지 않고 복사한다(레지스트리 왕복이 큰 몫, #192).
DEPS_CACHE_ENV = "KIT_VENDOR_DEPS_CACHE"

PYPI = "https://pypi.org/simple"
NPM = "https://registry.npmjs.org/"

# 비공개 패키지 레지스트리·ssh 접속 경로(일반 꼴). 키트 저장소 고유의 이름은
# `tools/vendor/deny.txt` — 그 목록이 묶음에 새지 않게 소스 묶음에서 뺀다.
# 실제 호스트 이름은 --deny-file 로 준다.
DENY = (
    r"npm\.pkg\.github\.com",
    r"maven\.pkg\.github\.com",
    r"ghcr\.io",
    r"git@[\w.-]+:",
    r"git\+ssh:/{2}",
    r"ssh:/{2}",
    r"\.ts\.net\b",
    # 키트 저장소 안에만 있는 문서·리뷰 번호(묶음에는 없다 — 가리키면 끊긴 참조가 된다).
    r"docs/design\.md",
    r"\bCLAUDE\.md\b",
    r"\bPR #\d+",
)
DENY_FILE = TEMPLATES / "deny.txt"
# 소스 묶음 중 막을 호스트를 이름으로 적어야 하는 납품 시험 도구(공개 이미지·차단 목록).
SCAN_EXEMPT = frozenset(
    {"tools/vendor-check.sh", "tools/vendor/demo-check.sh", "tools/vendor/Dockerfile"}
)
# §8 품질 문턱: 제3자 의존성에 GPL/AGPL 없음(LGPL 은 허용).
GPL = re.compile(r"(?<![L\w])A?GPL|GNU (Affero )?General Public License", re.IGNORECASE)
LGPL = re.compile(r"LGPL|Lesser General Public", re.IGNORECASE)

TEXT_SUFFIXES = {
    ".py", ".pyi", ".toml", ".cfg", ".txt", ".md", ".json", ".js", ".mjs", ".cjs", ".ts",
    ".tsx", ".d.ts", ".css", ".html", ".yml", ".yaml", ".sh", ".ini", ".lock", ".map",
    ".orig", "",
}  # fmt: skip


class VendorError(Exception):
    """묶음을 만들거나 검사하다 멈춘 까닭(사람이 읽는 한 줄)."""


@dataclass(frozen=True)
class Versions:
    django: str
    ui: str


def versions() -> Versions:
    py = tomllib.loads((ROOT / "django" / "pyproject.toml").read_text(encoding="utf-8"))
    ui = json.loads((ROOT / "ui" / "package.json").read_text(encoding="utf-8"))
    return Versions(django=str(py["project"]["version"]), ui=str(ui["version"]))


def _timed(cmd: Sequence[str], seconds: float) -> None:
    """0.5초 넘게 든 명령을 stderr 에 한 줄 남긴다(`KIT_VENDOR_TIMING_LOG` 면 그 파일에도) —
    묶음 만들기의 어느 토막이 긴지(PR 요약, #192)."""
    if seconds < 0.5:
        return
    line = f"[묶음 단계] {seconds:5.1f}초  {' '.join(cmd)[:90]}"
    print(line, file=sys.stderr)
    log = os.environ.get("KIT_VENDOR_TIMING_LOG")
    if log:
        with open(log, "a", encoding="utf-8") as handle:
            handle.write(line + "\n")


def run(cmd: Sequence[str], cwd: Path, *, stdout: int | None = None) -> str:
    started = time.monotonic()
    done = subprocess.run(
        list(cmd), cwd=cwd, check=False, text=True, stdout=stdout or subprocess.PIPE
    )
    _timed(cmd, time.monotonic() - started)
    if done.returncode != 0:
        raise VendorError(f"`{' '.join(cmd)}` 실패(종료 {done.returncode}, {cwd})")
    return done.stdout or ""


# ── 해시 ───────────────────────────────────────────────────────────────────────


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _files(vendor: Path) -> list[Path]:
    return sorted(
        p
        for p in vendor.rglob("*")
        if p.is_file() and p.relative_to(vendor).as_posix() != "SHA256SUMS"
    )


def write_sums(vendor: Path) -> None:
    """`sha256sum -c` 형식. 경로는 `vendor/` 기준, 정렬."""
    lines = [f"{sha256(p)}  {p.relative_to(vendor).as_posix()}\n" for p in _files(vendor)]
    (vendor / "SHA256SUMS").write_text("".join(lines), encoding="utf-8")


def verify_sums(vendor: Path) -> list[str]:
    """어긋난 것 목록(빠짐·더함·바뀜). 비었으면 맞다."""
    sums = vendor / "SHA256SUMS"
    if not sums.is_file():
        return ["SHA256SUMS 없음"]
    listed: dict[str, str] = {}
    for line in sums.read_text(encoding="utf-8").splitlines():
        digest, _, name = line.partition("  ")
        listed[name] = digest
    actual = {p.relative_to(vendor).as_posix(): p for p in _files(vendor)}
    problems = [f"빠짐: {name}" for name in sorted(listed.keys() - actual.keys())]
    problems += [f"목록에 없음: {name}" for name in sorted(actual.keys() - listed.keys())]
    problems += [
        f"해시 다름: {name}"
        for name in sorted(listed.keys() & actual.keys())
        if sha256(actual[name]) != listed[name]
    ]
    return problems


# ── 내부 이름 검사 ─────────────────────────────────────────────────────────────


def deny_patterns(deny_file: Path | None) -> re.Pattern[str]:
    patterns = list(DENY)
    extra = deny_file or (
        Path(os.environ["KIT_VENDOR_DENY_FILE"]) if os.environ.get("KIT_VENDOR_DENY_FILE") else None
    )
    if extra is not None and not extra.is_file():
        raise VendorError(f"내부 이름 목록 {extra} 가 없다")
    for path in (DENY_FILE, extra):
        if path is None or not path.is_file():
            continue
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip() and not line.lstrip().startswith("#"):
                patterns.append(line.strip())
    return re.compile("|".join(f"(?:{p})" for p in patterns), re.IGNORECASE)


def _is_text(name: str) -> bool:
    lowered = name.lower()
    return (
        any(lowered.endswith(s) for s in TEXT_SUFFIXES if s)
        or "." not in lowered.rsplit("/", 1)[-1]
    )


def _members(name: str, data: bytes) -> Iterator[tuple[str, bytes]]:
    """파일 하나와 그 안(휠·zip·tar.gz)의 텍스트 파일을 차례로 낸다."""
    lowered = name.lower()
    if lowered.endswith((".whl", ".zip")):
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            for info in archive.infolist():
                if not info.is_dir():
                    yield from _members(f"{name}!{info.filename}", archive.read(info))
    elif lowered.endswith((".tar.gz", ".tgz")):
        with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as archive:
            for member in archive.getmembers():
                handle = archive.extractfile(member) if member.isfile() else None
                if handle is not None:
                    yield from _members(f"{name}!{member.name}", handle.read())
    elif _is_text(name):
        yield name, data


def _exempt(name: str) -> bool:
    """`src/sandcorp-kit-<판>.tar.gz!sandcorp-kit-<판>/<저장소 경로>` 꼴만 본다."""
    if not name.startswith("src/") or "!" not in name:
        return False
    inner = name.split("!", 1)[1]
    return inner.partition("/")[2] in SCAN_EXEMPT


def _without_publish_config(name: str, text: str) -> str:
    """`package.json` 의 `publishConfig` 는 올릴 때만 쓰는 값이라 보지 않는다.

    `@sandcorp-kit/ui` 는 조직 비공개 레지스트리로만 올라가야 해서 그 주소를 적어 둔다(공개 npm
    유출 막기). 설치 경로(의존성·`resolved`·`.npmrc`)는 그대로 검사한다.
    """
    if not name.endswith("package.json"):
        return text
    try:
        manifest = json.loads(text)
    except json.JSONDecodeError:
        return text
    if not isinstance(manifest, dict) or "publishConfig" not in manifest:
        return text
    manifest.pop("publishConfig")
    return json.dumps(manifest, ensure_ascii=False)


def scan_internal(vendor: Path, deny: re.Pattern[str]) -> list[str]:
    """키트 산출물(압축 안까지)·npm 캐시 색인·휠하우스 파일 이름에서 내부 이름을 찾는다.

    제3자 패키지 본문(휠하우스 휠·npm 캐시 내용)은 보지 않는다 — 출처는 잠금 검사가 본다.
    """
    hits: list[str] = []
    for path in _files(vendor):
        rel = path.relative_to(vendor).as_posix()
        if rel.startswith("wheelhouse/") or rel.startswith("npm-cache/_cacache/content-v2/"):
            sources: Iterator[tuple[str, bytes]] = iter([(rel, b"")])
        elif rel.startswith("npm-cache/"):
            sources = iter([(rel, path.read_bytes())])
        else:
            sources = _members(rel, path.read_bytes())
        for name, data in sources:
            if _exempt(name):
                continue
            text = _without_publish_config(name, data.decode("utf-8", errors="replace"))
            for match in deny.finditer(name + "\n" + text):
                hits.append(f"{name}: {match.group(0)}")
    return hits


# ── 잠금·출처·라이선스 검사 ────────────────────────────────────────────────────


def check_uv_lock(lock: Path) -> list[str]:
    data = tomllib.loads(lock.read_text(encoding="utf-8"))
    problems: list[str] = []
    for package in data.get("package", []):
        source = package.get("source", {})
        name = package.get("name", "?")
        if "registry" in source and source["registry"].rstrip("/") != PYPI:
            problems.append(f"{lock.name}: {name} 레지스트리 {source['registry']}")
        if "git" in source or "url" in source:
            problems.append(f"{lock.name}: {name} 공개 레지스트리 밖 출처 {source}")
    return problems


def check_npm_lock(lock: Path) -> list[str]:
    data = json.loads(lock.read_text(encoding="utf-8"))
    problems: list[str] = []
    for key, package in data.get("packages", {}).items():
        resolved = package.get("resolved")
        if not key or resolved is None or package.get("link"):
            continue
        if not (resolved.startswith(NPM) or resolved.startswith("file:")):
            problems.append(f"{lock.name}: {key} 출처 {resolved}")
    return problems


def check_npmrc(project: Path) -> list[str]:
    rc = project / ".npmrc"
    if not rc.is_file():
        return []
    problems = []
    for line in rc.read_text(encoding="utf-8").splitlines():
        key, _, value = line.partition("=")
        if key.strip().endswith("registry") and value.strip().rstrip("/") + "/" != NPM:
            problems.append(f".npmrc: {line.strip()}")
    return problems


def wheel_licenses(wheel: Path) -> str:
    with zipfile.ZipFile(wheel) as archive:
        meta = next(n for n in archive.namelist() if n.endswith(".dist-info/METADATA"))
        text = archive.read(meta).decode("utf-8", errors="replace")
    head = text.split("\n\n", 1)[0]
    return "\n".join(
        line for line in head.splitlines() if line.startswith(("License", "Classifier: License"))
    )


def _gpl_only(text: str) -> bool:
    return bool(GPL.search(LGPL.sub("", text)))


def is_gpl(license_text: str) -> bool:
    """줄마다 본다. SPDX `A OR B` 는 고를 수 있으므로 모든 갈래가 GPL 일 때만 막는다
    (예: Pyphen 의 `GPL-2.0-or-later OR LGPL-2.1-or-later OR MPL-1.1` 은 MPL 을 고른다)."""
    for line in license_text.splitlines() or [license_text]:
        branches = re.split(r"\s+OR\s+", line.strip("() "))
        if all(_gpl_only(branch) for branch in branches):
            return True
    return False


def check_licenses(wheelhouse: Path | None, npm_lock: Path | None) -> list[str]:
    problems: list[str] = []
    if wheelhouse is not None and wheelhouse.is_dir():
        for wheel in sorted(wheelhouse.glob("*.whl")):
            text = wheel_licenses(wheel)
            if is_gpl(text):
                problems.append(f"{wheel.name}: {' / '.join(text.splitlines())}")
    if npm_lock is not None and npm_lock.is_file():
        packages = json.loads(npm_lock.read_text(encoding="utf-8")).get("packages", {})
        for key, package in packages.items():
            license_text = str(package.get("license", ""))
            if key and is_gpl(license_text):
                problems.append(f"{key}: {license_text}")
    return problems


# ── 만들기 ─────────────────────────────────────────────────────────────────────


def _fresh(path: Path) -> Path:
    if path.exists():
        shutil.rmtree(path)
    path.mkdir(parents=True)
    return path


def build_kit(vendor: Path) -> None:
    """휠·sdist·npm tgz·전체 소스·사용권·고지·변경 기록. 같은 커밋이면 같은 바이트가 나온다."""
    found = versions()
    vendor.mkdir(parents=True, exist_ok=True)
    run(["uv", "build", "--quiet", "--out-dir", str(_fresh(vendor / "python"))], ROOT / "django")
    ui = ROOT / "ui"
    if os.environ.get(UI_DIST_ENV) == "reuse" and (ui / "dist" / "styles.css").is_file():
        # CI 가 `ui/` 내용 해시 키로 복원한 빌드 결과 — 설치·빌드(tsc 약 10초)를 건너뛴다(#192).
        print("[묶음 단계] ui/dist 를 캐시에서 받아 설치·빌드를 건너뛴다", file=sys.stderr)
    else:
        if not (ui / "node_modules").is_dir():
            run(["pnpm", "install", "--frozen-lockfile"], ui)
        run(["pnpm", "run", "build"], ui)
    run(["npm", "pack", "--silent", "--pack-destination", str(_fresh(vendor / "npm"))], ui)
    source = _fresh(vendor / "src") / f"sandcorp-kit-{found.django}.tar.gz"
    run(
        ["git", "archive", "--format=tar.gz", f"--prefix=sandcorp-kit-{found.django}/",
         f"--output={source}", "HEAD", "--", "README.md", "spec", "django", "ui", "tools", "rust",
         f":(exclude){DENY_FILE.relative_to(ROOT).as_posix()}"],
        ROOT,
    )  # fmt: skip
    for name in ("LICENSE.md", "NOTICE.md", "README.md"):
        shutil.copyfile(TEMPLATES / name, vendor / name)
    shutil.copyfile(FONT_LICENSE, vendor / FONT_LICENSE.name)
    shutil.copyfile(ROOT / "django" / "CHANGELOG.md", vendor / "CHANGELOG-django.md")
    shutil.copyfile(ROOT / "ui" / "CHANGELOG.md", vendor / "CHANGELOG-ui.md")


def build_wheelhouse(vendor: Path, python_project: Path, python: str) -> None:
    """고객 `uv.lock` 그대로(해시 검증) 제3자 휠을 받는다. 플랫폼은 이 기계의 것."""
    wheelhouse = _fresh(vendor / "wheelhouse")
    with tempfile.TemporaryDirectory() as tmp:
        requirements = Path(tmp) / "requirements.txt"
        run(
            ["uv", "export", "--frozen", "--format", "requirements-txt", "--all-extras",
             "--all-groups", "--no-emit-project", "--no-emit-package", "sandcorp-kit",
             "--output-file", str(requirements), "--quiet"],
            python_project,
        )  # fmt: skip
        run(
            ["uv", "run", "--no-project", "--python", python, "--with", "pip", "--",
             "python", "-m", "pip", "download", "--quiet", "--disable-pip-version-check",
             "--only-binary=:all:", "--no-deps", "--require-hashes",
             "-r", str(requirements), "-d", str(wheelhouse)],
            python_project,
        )  # fmt: skip


@dataclass(frozen=True)
class Platform:
    """npm `os`·`cpu`·`libc` 값. 휠하우스처럼 묶음을 만드는 기계의 것이 기본."""

    os: str
    cpu: str
    libc: str

    @classmethod
    def here(cls) -> Platform:
        machine = platform.machine().lower()
        cpu = {"x86_64": "x64", "amd64": "x64", "aarch64": "arm64"}.get(machine, machine)
        libc = "musl" if "musl" in (platform.libc_ver()[0] or "musl") else "glibc"
        return cls(os=sys.platform, cpu=cpu, libc=libc)

    def accepts(self, package: dict[str, object]) -> bool:
        for key, value in (("os", self.os), ("cpu", self.cpu), ("libc", self.libc)):
            allowed = package.get(key)
            if isinstance(allowed, list) and not _npm_allows(allowed, value):
                return False
        return True


def _npm_allows(allowed: list[object], value: str) -> bool:
    names = [str(a) for a in allowed]
    if f"!{value}" in names:
        return False
    positive = [n for n in names if not n.startswith("!")]
    return not positive or value in positive


def npm_urls(lock: dict[str, dict[str, dict[str, object]]], target: Platform) -> list[str]:
    """잠금의 공개 패키지 중 대상 플랫폼에 깔리는 것(다른 플랫폼 전용 선택 의존성은 뺀다)."""
    return sorted(
        {
            str(p["resolved"])
            for p in lock.get("packages", {}).values()
            if str(p.get("resolved", "")).startswith(NPM) and target.accepts(p)
        }
    )


def build_npm_cache(vendor: Path, npm_project: Path, target: Platform) -> None:
    """고객 `package-lock.json` 의 공개 패키지를 npm 캐시에 넣는다(`npm ci --offline` 용)."""
    cache = _fresh(vendor / "npm-cache")
    lock = json.loads((npm_project / "package-lock.json").read_text(encoding="utf-8"))
    urls = npm_urls(lock, target)
    for start in range(0, len(urls), 100):
        run(["npm", "cache", "add", "--cache", str(cache), *urls[start : start + 100]], npm_project)
    # 캐시 손질 기록(_logs)은 묶음에 넣지 않는다.
    shutil.rmtree(cache / "_logs", ignore_errors=True)


CLAUSE_MARKS = "①②③④⑤"


def contract_clauses(text: str) -> dict[str, str]:
    """①–⑤ 조항 본문(번호로 시작하는 문단, 줄바꿈·공백·인용 `>` 는 하나로 맞춘다)."""
    clauses: dict[str, str] = {}
    for paragraph in re.split(r"\n\s*>?\s*\n", text):
        flat = " ".join(line.lstrip("> ").strip() for line in paragraph.splitlines()).strip()
        if flat[:1] in CLAUSE_MARKS:
            clauses[flat[0]] = re.sub(r"\s+", " ", flat)
    return clauses


def contract_problems(text: str) -> list[str]:
    """`vendor/LICENSE.md` 의 ①–⑤ 가 계약 문구(`tools/vendor/LICENSE.md`)와 글자까지 같은지."""
    expected = contract_clauses((TEMPLATES / "LICENSE.md").read_text(encoding="utf-8"))
    found = contract_clauses(text)
    problems = []
    for mark in CLAUSE_MARKS:
        if mark not in found:
            problems.append(f"LICENSE.md 에 {mark} 조항 없음")
        elif found[mark] != expected.get(mark):
            problems.append(f"LICENSE.md {mark} 조항이 계약 문구와 다름")
    return problems


# 고지 표에 반드시 있어야 하는 행(패키지 이름 → 라이선스)과 동봉해야 하는 원문.
NOTICE_ROWS = {"tailwindcss": "MIT", "Pretendard": "SIL OFL 1.1"}
# 원문은 키트 쪽 자리(`tools/vendor/`)에 둔다 — 데모 글꼴 폴더에 기대지 않는다.
FONT_LICENSE = TEMPLATES / "Pretendard-LICENSE.txt"


def notice_problems(vendor: Path) -> list[str]:
    """`NOTICE.md` 에 묶음에 들어가는 빌드 결과·글꼴의 행이 있고 글꼴 라이선스 원문이 동봉됐는지."""
    text = (vendor / "NOTICE.md").read_text(encoding="utf-8")
    rows = {
        cells[1].strip("` "): cells
        for line in text.splitlines()
        if line.startswith("|") and len(cells := line.split("|")) > 3
    }
    problems = []
    for name, license_name in NOTICE_ROWS.items():
        row = rows.get(name)
        if row is None:
            problems.append(f"NOTICE.md 에 {name} 행 없음")
        elif license_name not in "|".join(row):
            problems.append(f"NOTICE.md {name} 행에 {license_name} 없음")
    if not (vendor / FONT_LICENSE.name).is_file():
        problems.append(f"{FONT_LICENSE.name} 동봉 안 됨")
    return problems


@dataclass(frozen=True)
class Projects:
    python: Path | None
    npm: Path | None


def check(repo: Path, projects: Projects, deny: re.Pattern[str]) -> list[str]:
    vendor = repo / "vendor"
    problems = [f"SHA256SUMS — {p}" for p in verify_sums(vendor)]
    problems += [f"내부 이름 — {h}" for h in scan_internal(vendor, deny)]
    for name in ("LICENSE.md", "NOTICE.md"):
        if not (vendor / name).is_file():
            problems.append(f"계약 문구 — vendor/{name} 없음")
    if (vendor / "LICENSE.md").is_file():
        text = (vendor / "LICENSE.md").read_text(encoding="utf-8")
        problems += [f"계약 문구 — {p}" for p in contract_problems(text)]
    if (vendor / "NOTICE.md").is_file():
        problems += [f"고지 — {p}" for p in notice_problems(vendor)]
    npm_lock = None
    if projects.python is not None and (projects.python / "uv.lock").is_file():
        problems += [f"출처 — {p}" for p in check_uv_lock(projects.python / "uv.lock")]
        for name in ("pyproject.toml", "uv.lock"):
            text = (projects.python / name).read_text(encoding="utf-8")
            problems += [f"내부 이름 — {name}: {m.group(0)}" for m in deny.finditer(text)]
    if projects.npm is not None and (projects.npm / "package-lock.json").is_file():
        npm_lock = projects.npm / "package-lock.json"
        problems += [f"출처 — {p}" for p in check_npm_lock(npm_lock) + check_npmrc(projects.npm)]
        for name in ("package.json", "package-lock.json"):
            text = (projects.npm / name).read_text(encoding="utf-8")
            problems += [f"내부 이름 — {name}: {m.group(0)}" for m in deny.finditer(text)]
    problems += [f"라이선스 — {p}" for p in check_licenses(vendor / "wheelhouse", npm_lock)]
    return problems


def build(repo: Path, projects: Projects, *, with_deps: bool, python: str) -> None:
    vendor = repo / "vendor"
    build_kit(vendor)
    if with_deps:
        add_deps(repo, projects, python=python)
    write_sums(vendor)


def deps_key(projects: Projects, python: str) -> str:
    """제3자 의존성 묶음의 내용 주소 — 두 잠금 파일의 바이트·파이썬 판·묶음 만드는 기계(플랫폼)."""
    assert projects.python is not None and projects.npm is not None
    digest = hashlib.sha256()
    for lock in (projects.python / "uv.lock", projects.npm / "package-lock.json"):
        digest.update(lock.read_bytes())
    digest.update(f"|{python}|{Platform.here()}".encode())
    return digest.hexdigest()


def add_deps(repo: Path, projects: Projects, *, python: str) -> None:
    if projects.python is None or projects.npm is None:
        raise VendorError(
            "--with-deps 는 --python-project·--npm-project 가 필요하다(잠금 파일 자리)"
        )
    vendor = repo / "vendor"
    cache = os.environ.get(DEPS_CACHE_ENV)
    key = deps_key(projects, python) if cache else ""
    if cache:
        root = Path(cache)
        stamp = root / "key"
        if (
            stamp.is_file()
            and stamp.read_text(encoding="utf-8").strip() == key
            and (root / "wheelhouse").is_dir()
            and (root / "npm-cache").is_dir()
        ):
            # 같은 잠금·같은 기계 — 받아 둔 것을 복사한다. 설치할 때 해시를 다시 확인하므로
            # (`uv export` 의 해시·npm 무결성) 캐시가 바뀌었으면 컨테이너 안 설치가 실패한다.
            started = time.monotonic()
            shutil.copytree(root / "wheelhouse", _fresh(vendor / "wheelhouse"), dirs_exist_ok=True)
            shutil.copytree(root / "npm-cache", _fresh(vendor / "npm-cache"), dirs_exist_ok=True)
            _timed(["의존성 캐시에서 복사"], max(time.monotonic() - started, 0.5))
            return
    build_wheelhouse(vendor, projects.python, python)
    build_npm_cache(vendor, projects.npm, Platform.here())
    if cache:
        root = Path(cache)
        shutil.rmtree(root, ignore_errors=True)
        root.mkdir(parents=True)
        shutil.copytree(vendor / "wheelhouse", root / "wheelhouse")
        shutil.copytree(vendor / "npm-cache", root / "npm-cache")
        (root / "key").write_text(key + "\n", encoding="utf-8")


# ── 데모 고객 저장소 ───────────────────────────────────────────────────────────

# 데모 시험이 쓰는 키트 시험 도우미(django/tests/). 고객 저장소에는 복사본이 들어간다.
DEMO_TEST_HELPERS = (
    "people.py",
    "social.py",
    "oidc_hooks.py",
    "oauth.py",
    "mcp_helpers.py",
    "mail.py",
    "smtp.py",
    "fake_http.py",
    "event_compat.py",
    "dup_mcp_tools.py",
    "late_job.py",
    "documents_echo_child.py",
    "payments_helpers.py",  # 커머스 시나리오 시험이 쓰는 주체·결제 준비
    "shared_rows.py",  # 모듈 범위 공유 준비 틀(`example/tests` 가 쓴다 — conftest 가 건다)
    "inquiry_helpers.py",  # 문의함 시나리오·어댑터 시험이 쓰는 접수 준비·봉인 키 도우미
    "slack_helpers.py",  # Slack 시나리오 시험이 쓰는 서명한 요청·설치 줄·기록 카드 종류
    "lean_seed.py",  # 커머스·문의·운영 시나리오가 쓰는 가벼운 데모 시드(AI 실행·요약·사용량 생략)
)


def _copy_tracked(prefix: str, dest: Path) -> None:
    listed = run(["git", "ls-files", "-z", "--", prefix], ROOT).split("\0")
    for name in filter(None, listed):
        target = dest / Path(name).relative_to(prefix)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(ROOT / name, target)


def demo_pyproject(found: Versions, constraints: list[str]) -> str:
    kit = f"vendor/python/sandcorp_kit-{found.django}-py3-none-any.whl"
    pinned = "".join(f"    {json.dumps(c)},\n" for c in constraints)
    return (
        (TEMPLATES / "demo" / "pyproject.toml.in")
        .read_text(encoding="utf-8")
        .format(kit=kit, constraints=pinned)
    )


def kit_constraints() -> list[str]:
    """키트 CI 가 쓰는 판 그대로(기본 그룹: dev + django52) 고객 잠금을 고정한다."""
    out = run(
        ["uv", "export", "--frozen", "--format", "requirements-txt", "--all-extras", "--no-hashes",
         "--no-header", "--no-annotate", "--no-emit-project"],
        ROOT / "django",
    )  # fmt: skip
    return [line.strip() for line in out.splitlines() if line.strip() and not line.startswith("#")]


def demo(out: Path, *, with_deps: bool, python: str) -> Projects:
    """`django/example/` 을 고객 저장소 꼴로 옮기고 `vendor/` 만 바라보게 한다."""
    if out.exists() and any(out.iterdir()):
        raise VendorError(f"{out} 가 비어 있지 않다")
    found = versions()
    _copy_tracked("django/example", out)
    _copy_tracked("ops", out / "ops")  # 운영 템플릿(compose·백업·복원 점검)
    tests = out / "tests"
    for helper in DEMO_TEST_HELPERS:
        shutil.copy2(ROOT / "django" / "tests" / helper, tests / helper)
    for vectors in ("auth", "core/events", "mailbox/recorded"):
        shutil.copytree(ROOT / "spec" / "vectors" / vectors, tests / "spec_vectors" / vectors)
    shutil.copy2(TEMPLATES / "demo" / "vectors.py", tests / "vectors.py")
    shutil.copy2(ROOT / "django" / "conftest.py", out / "conftest.py")
    (out / "README.md").write_text(
        (TEMPLATES / "demo" / "README.md").read_text(encoding="utf-8"), encoding="utf-8"
    )

    projects = Projects(python=out, npm=out / "web")
    build_kit(out / "vendor")

    (out / "pyproject.toml").write_text(demo_pyproject(found, kit_constraints()), encoding="utf-8")
    run(["uv", "lock", "--quiet", "--python", python], out)

    web = out / "web"
    package = json.loads((web / "package.json").read_text(encoding="utf-8"))
    package["dependencies"]["@sandcorp-kit/ui"] = (
        f"file:../vendor/npm/sandcorp-kit-ui-{found.ui}.tgz"
    )
    (web / "package.json").write_text(json.dumps(package, indent=2) + "\n", encoding="utf-8")
    (web / ".npmrc").unlink(missing_ok=True)
    run(
        ["npm", "install", "--package-lock-only", "--ignore-scripts", "--no-audit", "--no-fund"],
        web,
    )

    if with_deps:
        add_deps(out, projects, python=python)
    write_sums(out / "vendor")
    return projects


# ── CLI ────────────────────────────────────────────────────────────────────────


def _projects(repo: Path, args: argparse.Namespace) -> Projects:
    return Projects(
        python=repo / args.python_project if args.python_project is not None else None,
        npm=repo / args.npm_project if args.npm_project is not None else None,
    )


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="kit-vendor", description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("build", "check", "demo"):
        cmd = sub.add_parser(name)
        cmd.add_argument("repo", type=Path)
        cmd.add_argument("--deny-file", type=Path)
        if name != "demo":
            cmd.add_argument("--python-project", help="고객 저장소 안 pyproject·uv.lock 자리")
            cmd.add_argument("--npm-project", help="고객 저장소 안 package-lock.json 자리")
        if name != "check":
            cmd.add_argument("--with-deps", action="store_true")
            cmd.add_argument("--python", default="3.12", help="휠하우스를 받을 Python 판")
    args = parser.parse_args(argv)
    repo: Path = args.repo.resolve()
    try:
        deny = deny_patterns(args.deny_file)
        if args.command == "demo":
            projects = demo(repo, with_deps=args.with_deps, python=args.python)
        else:
            projects = _projects(repo, args)
            if args.command == "build":
                build(repo, projects, with_deps=args.with_deps, python=args.python)
        problems = check(repo, projects, deny)
    except VendorError as error:
        print(f"kit-vendor: {error}", file=sys.stderr)
        return 2
    for problem in problems:
        print(problem, file=sys.stderr)
    if problems:
        print(f"kit-vendor: 검사 실패 {len(problems)}건", file=sys.stderr)
        return 1
    print(f"kit-vendor: {repo / 'vendor'} 검사 통과")
    return 0


if __name__ == "__main__":
    sys.exit(main())
