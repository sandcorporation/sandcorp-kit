"""PDF 렌더링 감독(spec/modules/documents.md 「렌더링 경계」).

부모 프로세스는 WeasyPrint 를 import 하지 않는다. 문서 HTML 을 만들어 자식 프로세스
(`render_child.py`)에 넘기고, 시간 한도(기본 30초)를 넘기면 프로세스 그룹째 죽인다. 메모리
(기본 512MB)·CPU 상한은 자식이 스스로 건다(`RLIMIT_AS`·`RLIMIT_CPU`). 자식은 환경 변수를 거의
물려받지 않고(비밀 없음) 네트워크도 쓰지 않는다.

실패는 모두 `RenderFailed(reason)` 이다 — `timeout`·`memory`·`crashed`·`render_error`·`output`
(자식 출력이 PDF 가 아님)·`font_fallback`(허용 글꼴 밖의 글꼴이 쓰임)·
`unavailable`(WeasyPrint 없음).
오류에 템플릿·데이터 조각을 싣지 않는다.
"""

from __future__ import annotations

import base64
import json
import os
import re
import signal
import subprocess
import sys
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import cast

from sandcorp_kit.core.conf import kit_settings
from sandcorp_kit.core.errors import FeatureUnavailable
from sandcorp_kit.core.ext.registry import require_testing
from sandcorp_kit.documents.errors import RenderFailed

PACKAGE = Path(__file__).resolve().parent
CHILD = PACKAGE / "render_child.py"
STATIC_ROOT = PACKAGE / "static" / "kit_documents"

DEFAULT_TIMEOUT = 30
DEFAULT_MEMORY_MB = 512
MAX_PDF_BYTES = 50 * 1024 * 1024
# 자식에게 물려주는 환경 변수 — 라이브러리 위치·로케일·글꼴 설정뿐. 비밀은 없다.
_ENV_KEEP = (
    "PATH",
    "LANG",
    "LC_ALL",
    "LD_LIBRARY_PATH",
    "DYLD_LIBRARY_PATH",
    "DYLD_FALLBACK_LIBRARY_PATH",
    "FONTCONFIG_FILE",
    "FONTCONFIG_PATH",
    "XDG_DATA_DIRS",
    "VIRTUAL_ENV",
    "PYTHONHOME",
)
# 글꼴 계열 이름 비교는 공백·하이픈을 지우고 소문자로 — `Noto Sans KR` = `NotoSansKR`.
DEFAULT_ALLOWED_FONTS = ("Pretendard", "NotoSansKR")

_command: list[str] | None = None


@dataclass(frozen=True, slots=True)
class FileInput:
    """자식에게 줄 `StoredFile` 바이트(부모가 테넌트·권한을 확인해 읽었다)."""

    content_type: str
    data: bytes


@dataclass(frozen=True, slots=True)
class Rendered:
    pdf: bytes
    pages: int
    fonts: tuple[str, ...]
    refused: Mapping[str, int]


@dataclass(frozen=True, slots=True)
class Limits:
    timeout: float
    memory_mb: int
    allowed_fonts: tuple[str, ...]


def limits() -> Limits:
    conf = cast(Mapping[str, object], kit_settings().get("DOCUMENTS", {}))
    timeout = conf.get("RENDER_TIMEOUT", DEFAULT_TIMEOUT)
    memory = conf.get("RENDER_MEMORY_MB", DEFAULT_MEMORY_MB)
    fonts = conf.get("ALLOWED_FONTS", DEFAULT_ALLOWED_FONTS)
    assert isinstance(timeout, int | float) and isinstance(memory, int)
    assert isinstance(fonts, tuple | list)
    return Limits(float(timeout), memory, tuple(str(name) for name in fonts))


@contextmanager
def use_command(argv: Sequence[str]) -> Iterator[None]:
    """시험에서만: 자식 명령을 바꾼다(시간·메모리 감독을 가벼운 가짜 자식으로 시험한다)."""
    require_testing("documents.render.use_command")
    global _command
    before, _command = _command, list(argv)
    try:
        yield
    finally:
        _command = before


def _normalize(name: str) -> str:
    return re.sub(r"[\s_-]+", "", name).lower()


def font_allowed(family: str, allowed: Sequence[str]) -> bool:
    """글꼴 계열이 허용 목록(접두 비교, 부분집합 이름 `ABCDEF+` 는 이미 떼어졌다)에 드나."""
    flat = _normalize(family)
    return any(flat.startswith(_normalize(name)) for name in allowed)


def _env() -> dict[str, str]:
    env = {name: os.environ[name] for name in _ENV_KEEP if name in os.environ}
    env.setdefault("PATH", "/usr/local/bin:/usr/bin:/bin")
    env["PYTHONIOENCODING"] = "utf-8"
    return env


def _argv() -> list[str]:
    return list(_command) if _command is not None else [sys.executable, "-I", str(CHILD)]


def _kill(process: subprocess.Popen[bytes]) -> None:
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        process.kill()


def _signal_reason(code: int) -> str:
    return "timeout" if -code == getattr(signal, "SIGXCPU", None) else "crashed"


def run_child(payload: Mapping[str, object], limit: Limits) -> tuple[Mapping[str, object], bytes]:
    """자식을 띄워 입력을 주고 (머리 JSON, PDF 바이트)를 받는다. 실패는 `RenderFailed`."""
    body = json.dumps(
        {**payload, "memory_mb": limit.memory_mb, "cpu_seconds": int(limit.timeout) + 2}
    ).encode("utf-8")
    try:
        process = subprocess.Popen(
            _argv(),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env=_env(),
            start_new_session=True,
            close_fds=True,
        )
    except OSError:
        raise RenderFailed("unavailable") from None
    try:
        out, _ = process.communicate(body, timeout=limit.timeout)
    except subprocess.TimeoutExpired:
        _kill(process)
        process.communicate()
        raise RenderFailed("timeout") from None
    finally:
        if process.poll() is None:
            _kill(process)
            process.wait()
    head, newline, pdf = out.partition(b"\n")
    try:
        header = json.loads(head) if newline else None
    except ValueError:
        header = None
    if process.returncode < 0:
        raise RenderFailed(_signal_reason(process.returncode))
    if not isinstance(header, dict):
        raise RenderFailed("output")
    if header.get("ok") is not True:
        reason = header.get("reason")
        raise RenderFailed(reason if isinstance(reason, str) and reason else "render_error")
    return header, pdf


def render(html: str, files: Mapping[str, FileInput]) -> Rendered:
    """완성된 문서 HTML 을 PDF 로. 허용 글꼴 밖의 글꼴이 하나라도 쓰이면 `RenderFailed`."""
    limit = limits()
    payload = {
        "html": html,
        "static_root": str(STATIC_ROOT),
        "files": {
            ident: {
                "content_type": item.content_type,
                "b64": base64.b64encode(item.data).decode("ascii"),
            }
            for ident, item in files.items()
        },
    }
    header, pdf = run_child(payload, limit)
    if not pdf.startswith(b"%PDF-") or len(pdf) > MAX_PDF_BYTES:
        raise RenderFailed("output")
    raw_fonts = header.get("fonts")
    fonts = tuple(str(name) for name in raw_fonts) if isinstance(raw_fonts, list) else ()
    if not fonts or any(not font_allowed(name, limit.allowed_fonts) for name in fonts):
        raise RenderFailed("font_fallback")
    pages = header.get("pages")
    refused = header.get("refused")
    return Rendered(
        pdf=pdf,
        pages=pages if isinstance(pages, int) else 0,
        fonts=fonts,
        refused={str(k): int(v) for k, v in refused.items()} if isinstance(refused, dict) else {},
    )


def require_renderer() -> None:
    """WeasyPrint 가 이 환경에서 import 되는지 — 아니면 `FeatureUnavailable`(501)."""
    probe = subprocess.run(
        [sys.executable, "-I", "-c", "import weasyprint"],
        capture_output=True,
        env=_env(),
        timeout=30,
        check=False,
    )
    if probe.returncode != 0:
        raise FeatureUnavailable("documents", "문서 PDF 렌더러(WeasyPrint)를 쓸 수 없다")
