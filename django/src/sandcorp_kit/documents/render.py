"""PDF 렌더링 감독(spec/modules/documents.md 「렌더링 경계」).

부모 프로세스는 WeasyPrint 를 import 하지 않는다. 문서 HTML 을 만들어 자식 프로세스
(`render_child.py`)에 넘기고, 시간 한도(기본 30초)를 넘기면 프로세스 그룹째 죽인다. 메모리
(기본 512MB)·CPU 상한은 자식이 스스로 건다(`RLIMIT_AS`·`RLIMIT_CPU`). 자식은 환경 변수를 거의
물려받지 않고(비밀 없음) 네트워크도 쓰지 않는다. Linux 에서는 자식을 미리 띄운 렌더러
(`_Forkserver`)가 `fork` 해 만든다 — 한도·격리·입출력은 새로 띄운 자식과 같다.

실패는 모두 `RenderFailed(reason)` 이다 — `timeout`·`memory`·`crashed`·`render_error`·`output`
(자식 출력이 PDF 가 아님)·`font_fallback`(허용 글꼴 밖의 글꼴이 쓰임)·
`unavailable`(WeasyPrint 없음).
오류에 템플릿·데이터 조각을 싣지 않는다.
"""

from __future__ import annotations

import base64
import contextlib
import json
import os
import re
import select
import selectors
import signal
import socket
import subprocess
import sys
import threading
import time
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol, cast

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


class _Child(Protocol):
    """띄운 자식 하나 — 표준 입력에 쓸 fd, 표준 출력을 읽을 fd, 끝을 기다리는 법."""

    pid: int
    stdin: int
    stdout: int

    def wait(self, timeout: float | None) -> int | None:
        """끝났으면 `Popen.returncode` 꼴 종료 코드(신호면 음수), `timeout` 안에 안 끝나면 None."""
        ...

    def close(self) -> None: ...


class _Spawned:
    """`subprocess.Popen` 으로 띄운 자식(`use_command`·Linux 밖·`RENDER_FORKSERVER=False`)."""

    def __init__(self, process: subprocess.Popen[bytes]) -> None:
        assert process.stdin is not None and process.stdout is not None
        self.process = process
        self.pid = process.pid
        self.stdin = process.stdin.fileno()
        self.stdout = process.stdout.fileno()

    def wait(self, timeout: float | None) -> int | None:
        try:
            return self.process.wait(timeout)
        except subprocess.TimeoutExpired:
            return None

    def close(self) -> None:
        for stream in (self.process.stdin, self.process.stdout):
            if stream is not None:
                stream.close()


class _Forked:
    """미리 띄운 프로세스(`_Forkserver`)가 갈라 준 자식. 끝은 상태 관으로 받는다."""

    def __init__(self, pid: int, stdin: int, stdout: int, status: int, rest: bytes) -> None:
        self.pid, self.stdin, self.stdout, self._status, self._rest = (
            pid,
            stdin,
            stdout,
            status,
            rest,
        )
        self._closed = False

    def wait(self, timeout: float | None) -> int | None:
        line = _read_line(self._status, self._rest, timeout)
        if line is None:
            return None
        self._rest = b""
        try:
            code, cpu = line.split()
            global _forked_cpu
            _forked_cpu += float(cpu)
            return int(code)
        except ValueError:  # 미리 띄운 프로세스가 거두기 전에 죽었다
            return -signal.SIGKILL

    def close(self) -> None:
        if not self._closed:
            self._closed = True
            for fd in (self.stdin, self.stdout, self._status):
                with contextlib.suppress(OSError):  # 표준 입력은 이미 닫았을 수 있다
                    os.close(fd)


def _read_line(fd: int, rest: bytes, timeout: float | None) -> bytes | None:
    """`fd` 에서 한 줄(앞서 읽고 남은 `rest` 부터). 시간 안에 안 오면 None, 닫히면 남은 것."""
    deadline = None if timeout is None else time.monotonic() + timeout
    buffer = rest
    while b"\n" not in buffer:
        left = None if deadline is None else deadline - time.monotonic()
        if left is not None and left <= 0:
            return None
        ready, _, _ = select.select([fd], [], [], left)
        if not ready:
            return None
        chunk = os.read(fd, 256)
        if not chunk:
            return buffer
        buffer += chunk
    return buffer


class _Forkserver:
    """WeasyPrint 를 적재해 둔 프로세스(`python -I render_child.py --serve <fd>`, 부모 프로세스마다
    하나).

    자식을 렌더링마다 새로 띄우면 파이썬 기동·WeasyPrint import·글꼴 설정 읽기에 0.4~1초가 든다. 이
    프로세스는 처음 렌더링 때 한 번 뜨고(환경·`-I`·새 세션은 자식과 같다), 요청마다 `fork` 한 자식이
    새 세션·한도·소켓 막기를 걸고 `main()` 을 돈다 — 한도·격리·출력은 새로 띄운 자식과 같다.
    """

    def __init__(self) -> None:
        mine, theirs = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        try:
            self.process = subprocess.Popen(
                [sys.executable, "-I", str(CHILD), "--serve", str(theirs.fileno())],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                env=_env(),
                start_new_session=True,
                close_fds=True,
                pass_fds=(theirs.fileno(),),
            )
        except OSError:
            mine.close()
            raise
        finally:
            theirs.close()
        self.control = mine
        self.owner = os.getpid()
        self.lock = threading.Lock()

    def usable(self) -> bool:
        return self.owner == os.getpid() and self.process.poll() is None

    def start(self, timeout: float) -> _Forked:
        stdin_r, stdin_w = os.pipe()
        stdout_r, stdout_w = os.pipe()
        status_r, status_w = os.pipe()
        try:
            with self.lock:
                socket.send_fds(self.control, [b"R"], [stdin_r, stdout_w, status_w])
        except OSError:
            for fd in (stdin_w, stdout_r, status_r):
                os.close(fd)
            raise
        finally:
            for fd in (stdin_r, stdout_w, status_w):
                os.close(fd)
        line = _read_line(status_r, b"", timeout)
        head, _, rest = (line or b"").partition(b"\n")
        if not head.strip().isdigit():
            for fd in (stdin_w, stdout_r, status_r):
                os.close(fd)
            raise OSError("미리 띄운 렌더러가 자식을 띄우지 못했다")
        return _Forked(int(head), stdin_w, stdout_r, status_r, rest)

    def close(self) -> None:
        self.control.close()
        if self.owner == os.getpid():
            try:
                self.process.wait(5)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait()


_forkserver: _Forkserver | None = None
_forkserver_lock = threading.Lock()
_forked_cpu = 0.0


def _get_forkserver(fresh: bool = False) -> _Forkserver:
    global _forkserver
    with _forkserver_lock:
        if fresh or _forkserver is None or not _forkserver.usable():
            if _forkserver is not None and _forkserver.owner == os.getpid():
                _forkserver.close()
            _forkserver = _Forkserver()
        return _forkserver


def stop_forkserver() -> None:
    """미리 띄운 렌더러를 내린다(다음 렌더링 때 다시 뜬다). 시험·종료 정리용."""
    global _forkserver
    with _forkserver_lock:
        if _forkserver is not None and _forkserver.owner == os.getpid():
            _forkserver.close()
        _forkserver = None


def forkserver_pid() -> int | None:
    """미리 띄운 렌더러의 pid(떠 있지 않으면 None)."""
    server = _forkserver
    return server.process.pid if server is not None and server.usable() else None


def forked_cpu_seconds() -> float:
    """미리 띄운 렌더러가 갈라 준 자식들이 쓴 CPU 초 합계 — `RUSAGE_CHILDREN` 에 잡히지 않는 몫."""
    return _forked_cpu


def _use_forkserver() -> bool:
    conf = cast(Mapping[str, object], kit_settings().get("DOCUMENTS", {}))
    return (
        _command is None and sys.platform == "linux" and conf.get("RENDER_FORKSERVER", True) is True
    )


def _start(timeout: float) -> _Child:
    if _use_forkserver():
        try:
            return _get_forkserver().start(timeout)
        except OSError:  # 미리 띄운 렌더러가 죽었다 — 한 번 새로 띄운다
            try:
                return _get_forkserver(fresh=True).start(timeout)
            except OSError:
                raise RenderFailed("unavailable") from None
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
    return _Spawned(process)


def _kill(child: _Child) -> None:
    try:
        os.killpg(child.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        if isinstance(child, _Spawned):
            child.process.kill()


def _signal_reason(code: int) -> str:
    return "timeout" if -code == getattr(signal, "SIGXCPU", None) else "crashed"


def _exchange(child: _Child, body: bytes, deadline: float) -> bytes | None:
    """입력을 다 쓰고 출력을 끝까지 읽는다. 마감 안에 못 끝나면 None."""
    os.set_blocking(child.stdin, False)
    chunks: list[bytes] = []
    sent = 0
    with selectors.DefaultSelector() as selector:
        selector.register(child.stdin, selectors.EVENT_WRITE)
        selector.register(child.stdout, selectors.EVENT_READ)
        writing = True
        while True:
            left = deadline - time.monotonic()
            if left <= 0:
                return None
            for key, _ in selector.select(left):
                if key.fd == child.stdin:
                    try:
                        sent += os.write(child.stdin, body[sent : sent + 65536])
                    except BrokenPipeError:  # 자식이 입력을 다 읽기 전에 끝났다
                        sent = len(body)
                    if sent >= len(body) and writing:
                        writing = False
                        selector.unregister(child.stdin)
                        _close_stdin(child)  # 자식이 입력의 끝을 본다
                else:
                    chunk = os.read(child.stdout, 1 << 20)
                    if not chunk:
                        return b"".join(chunks)
                    chunks.append(chunk)


def _close_stdin(child: _Child) -> None:
    if isinstance(child, _Spawned):
        assert child.process.stdin is not None
        child.process.stdin.close()
    else:
        os.close(child.stdin)
        child.stdin = -1


def run_child(payload: Mapping[str, object], limit: Limits) -> tuple[Mapping[str, object], bytes]:
    """자식을 띄워 입력을 주고 (머리 JSON, PDF 바이트)를 받는다. 실패는 `RenderFailed`."""
    body = json.dumps(
        {**payload, "memory_mb": limit.memory_mb, "cpu_seconds": int(limit.timeout) + 2}
    ).encode("utf-8")
    deadline = time.monotonic() + limit.timeout
    child = _start(limit.timeout)
    code: int | None = None
    try:
        out = _exchange(child, body, deadline)
        if out is not None:
            code = child.wait(max(deadline - time.monotonic(), 0.0))
        if out is None or code is None:
            _kill(child)
            child.wait(None)
            raise RenderFailed("timeout")
    finally:
        if code is None:
            _kill(child)
            child.wait(None)
        child.close()
    head, newline, pdf = out.partition(b"\n")
    try:
        header = json.loads(head) if newline else None
    except ValueError:
        header = None
    if code < 0:
        raise RenderFailed(_signal_reason(code))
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
