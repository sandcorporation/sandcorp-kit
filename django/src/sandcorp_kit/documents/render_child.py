"""PDF 렌더링 자식 프로세스(spec/modules/documents.md 「렌더링 경계」).

부모(`render.py`)가 `python -I render_child.py` 로 띄우고 표준 입력에 JSON 한 덩어리를 준다.
이 파일은 키트도 Django 도 import 하지 않는다 — 표준 라이브러리와 WeasyPrint 뿐이다.
(부모가 파일 경로로 실행한다. 시험은 정책 함수를 import 해서 직접 부른다.)

입력(JSON): `html`(완성된 문서), `static_root`(키트 정적 폴더의 글꼴·이미지 자리), `files`
(`{<파일 id>: {"content_type", "b64"}}` — 부모가 테넌트·권한을 확인해 읽은 `StoredFile` 바이트),
`memory_mb`·`cpu_seconds`(상한).
출력(표준 출력): JSON 한 줄 + 개행, 그 뒤에 PDF 바이트.
`{"ok": true, "pages", "fonts": [쓴 글꼴 계열], "refused": {이유: 횟수}}` 또는
`{"ok": false, "reason": "memory"|"render_error"|"unavailable"|"input"}`.

바깥 자원 정책(`resolve`): 허용은 둘뿐이다.
- `kit-static:<상대 경로>` — 키트 정적 폴더 안의 글꼴·이미지. 경로를 정규화하고
  실제 경로(`realpath`)로 푼 뒤 폴더 접두어와 비교한다(`..`·심볼릭 링크로 벗어나지 못한다).
- `kit-file:<파일 id>` — 부모가 미리 읽어 준 `StoredFile` 이미지.
`file://`·`http(s)://`·`data:`·`ftp:`·상대 주소 등 나머지는 거부한다. 거부는 렌더링을 멈추지 않고
그 자원만 빠진다(WeasyPrint 가 건너뜀) — 횟수만 `refused` 로 부모에게 알린다. 자식은 소켓도
막는다(마지막 방어선: 정책을 우회하는 코드가 있어도 요청이 나가지 않는다).
"""

from __future__ import annotations

import base64
import binascii
import contextlib
import json
import os
import posixpath
import re
import sys
from collections.abc import Mapping
from typing import Any
from urllib.parse import unquote

STATIC_SCHEME = "kit-static:"
FILE_SCHEME = "kit-file:"
FILE_ID = re.compile(r"[0-9A-Z]{26}")

STATIC_TYPES: Mapping[str, str] = {
    ".otf": "font/otf",
    ".ttf": "font/ttf",
    ".woff": "font/woff",
    ".woff2": "font/woff2",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
}
FILE_TYPES = frozenset({"image/png", "image/jpeg", "image/gif"})

EXIT_OK = 0
EXIT_FAILED = 3


class Refusal(Exception):
    """정책이 거부한 자원. `reason` 은 URL 을 담지 않는 이름(`scheme`·`static`·`file`)."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def static_file(url: str, root: str) -> tuple[str, str]:
    """`kit-static:` 주소 → (실제 경로, 내용 형식). 정적 폴더 밖이면 `Refusal`."""
    relative = unquote(url[len(STATIC_SCHEME) :]).lstrip("/")
    if not relative or "\x00" in relative or "\\" in relative:
        raise Refusal("static")
    normalized = posixpath.normpath(relative)
    if normalized.startswith("..") or posixpath.isabs(normalized):
        raise Refusal("static")
    content_type = STATIC_TYPES.get(posixpath.splitext(normalized)[1].lower())
    if content_type is None:
        raise Refusal("static")
    base = os.path.realpath(root)
    path = os.path.realpath(os.path.join(base, normalized))
    if not path.startswith(base + os.sep) or not os.path.isfile(path):
        raise Refusal("static")
    return path, content_type


def stored_file(url: str, files: Mapping[str, Mapping[str, str]]) -> tuple[bytes, str]:
    """`kit-file:` 주소 → (바이트, 내용 형식). 부모가 준 것이 아니면 `Refusal`."""
    ident = url[len(FILE_SCHEME) :]
    entry = files.get(ident) if FILE_ID.fullmatch(ident) else None
    if entry is None or entry.get("content_type") not in FILE_TYPES:
        raise Refusal("file")
    try:
        return base64.b64decode(entry["b64"], validate=True), entry["content_type"]
    except (KeyError, binascii.Error):
        raise Refusal("file") from None


def resolve(url: str, root: str, files: Mapping[str, Mapping[str, str]]) -> tuple[bytes | str, str]:
    """허용 자원이면 (바이트 또는 정적 파일 경로, 형식). 아니면 `Refusal`(스킴 이름)."""
    lowered = url.lower()
    if lowered.startswith(STATIC_SCHEME):
        path, content_type = static_file(url, root)
        return path, content_type
    if lowered.startswith(FILE_SCHEME):
        return stored_file(url, files)
    scheme = re.match(r"^([a-z][a-z0-9+.-]*):", lowered)
    raise Refusal(scheme.group(1) if scheme else "relative")


def block_network() -> None:
    """소켓을 만들거나 이름을 푸는 호출을 모두 막는다 — 정책을 우회해도 요청은 나가지 않는다."""
    import socket

    def refuse(
        *args: object, **kwargs: object
    ) -> Any:  # Any: 표준 라이브러리 서명을 대신하는 거부 함수
        raise OSError("문서 렌더러는 네트워크를 쓰지 않는다")

    class _NoSocket(socket.socket):  # noqa: TID251 — 자식은 소켓을 막는 쪽이다
        def __init__(self, *args: object, **kwargs: object) -> None:
            refuse()

    socket.socket = _NoSocket  # type: ignore[misc]  # noqa: TID251
    socket.create_connection = refuse  # noqa: TID251
    socket.getaddrinfo = refuse  # noqa: TID251
    socket.gethostbyname = refuse


def set_limits(memory_mb: int, cpu_seconds: int) -> None:
    try:
        import resource
    except ImportError:  # Windows — 부모의 시간 한도만 남는다
        return
    # core 를 먼저 — 메모리·CPU 한도가 보이면(시험의 /proc 감시) core 한도도 이미 걸려 있다.
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    if memory_mb > 0:
        limit = memory_mb * 1024 * 1024
        resource.setrlimit(resource.RLIMIT_AS, (limit, limit))
    if cpu_seconds > 0:
        resource.setrlimit(resource.RLIMIT_CPU, (cpu_seconds, cpu_seconds + 1))


def _answer(header: Mapping[str, object], pdf: bytes = b"") -> None:
    out = sys.stdout.buffer
    out.write(json.dumps(header, ensure_ascii=False).encode("utf-8") + b"\n")
    out.write(pdf)
    out.flush()


def render(payload: Mapping[str, Any]) -> tuple[dict[str, object], bytes]:  # Any: 입력 JSON
    """문서를 PDF 로. WeasyPrint 는 여기서만 import 한다."""
    from weasyprint import HTML
    from weasyprint.urls import URLFetcher, URLFetcherResponse

    root = str(payload["static_root"])
    files: Mapping[str, Mapping[str, str]] = payload.get("files") or {}
    refused: dict[str, int] = {}

    class GuardedFetcher(URLFetcher):  # type: ignore[misc]  # weasyprint 는 형이 없다
        def fetch(self, url: str, headers: object = None) -> Any:  # Any: WeasyPrint 응답
            try:
                body, content_type = resolve(url, root, files)
            except Refusal as refusal:
                refused[refusal.reason] = refused.get(refusal.reason, 0) + 1
                raise ValueError(f"허용하지 않는 자원({refusal.reason})") from None
            if isinstance(body, str):  # 정적 폴더의 파일
                with open(body, "rb") as handle:
                    body = handle.read()
            return URLFetcherResponse(url, body, {"Content-Type": content_type})

    document = HTML(
        string=str(payload["html"]), base_url=None, url_fetcher=GuardedFetcher()
    ).render()
    pdf = document.write_pdf()
    families = sorted({font.family for font in document.fonts.values()})
    header: dict[str, object] = {
        "ok": True,
        "pages": len(document.pages),
        "fonts": families,
        "refused": refused,
    }
    return header, pdf


def main() -> int:
    try:
        payload = json.loads(sys.stdin.buffer.read())
        memory_mb, cpu = int(payload.get("memory_mb", 0)), int(payload.get("cpu_seconds", 0))
    except (ValueError, TypeError):
        _answer({"ok": False, "reason": "input"})
        return EXIT_FAILED
    set_limits(memory_mb, cpu)
    block_network()
    try:
        import weasyprint  # noqa: F401 — 없거나 pango 를 못 찾으면 여기서 난다
    except MemoryError:
        _answer({"ok": False, "reason": "memory"})
        return EXIT_FAILED
    except (ImportError, OSError):
        _answer({"ok": False, "reason": "unavailable"})
        return EXIT_FAILED
    try:
        header, pdf = render(payload)
    except MemoryError:
        _answer({"ok": False, "reason": "memory"})
        return EXIT_FAILED
    except Exception:  # 템플릿·데이터 탓의 렌더링 오류 — 내용은 싣지 않는다
        _answer({"ok": False, "reason": "render_error"})
        return EXIT_FAILED
    _answer(header, pdf)
    return EXIT_OK


def _run_forked(stdin_fd: int, stdout_fd: int) -> None:
    """미리 띄운 프로세스에서 갈라진 자식: 새 세션, 표준 입출력은 받은 관으로, 나머지 fd 는 닫고
    `main()`."""
    import signal

    os.setsid()
    signal.set_wakeup_fd(-1)
    signal.signal(signal.SIGCHLD, signal.SIG_DFL)
    os.dup2(stdin_fd, 0)
    os.dup2(stdout_fd, 1)
    os.closerange(3, os.sysconf("SC_OPEN_MAX"))
    code = EXIT_FAILED
    try:
        code = main()
    finally:
        os._exit(code)


def serve(control_fd: int) -> int:
    """미리 띄운 프로세스(부모 `render.py` 의 `_Forkserver`). WeasyPrint 를 한 번 적재해 두고
    요청마다 갈라진다.

    요청 하나 = 제어 소켓으로 받은 fd 셋(자식의 표준 입력·표준 출력, 상태 관). 갈라진 자식은
    `main()` 을 그대로 돈다(입력 읽기 → 한도 → 소켓 막기 → 렌더링). 상태 관에는 먼저 `<pid>\\n`,
    자식을 거둔 뒤 `<종료 코드> <CPU 초>\\n` 을 쓴다(종료 코드는 `Popen.returncode` 꼴 —
    신호면 음수).
    제어 소켓이 닫히면(부모가 끝남) 끝난다.
    """
    import shutil
    import socket
    import tempfile

    control = socket.socket(fileno=control_fd)  # noqa: TID251 — 부모와의 제어 소켓(네트워크 아님)
    block_network()  # 이 프로세스는 네트워크를 쓰지 않는다 — 자식도 물려받는다(자식이 다시 건다)
    # 부모가 넘기는 환경에는 HOME 이 없어 fontconfig 가 캐시를 못 써서, 문서마다 시스템 글꼴을 다시
    # 훑는다(렌더링 한 번 0.06 → 0.45초). 이 프로세스만의 캐시 폴더(0700, 끝날 때 지움)를 준다.
    cache = None
    if "XDG_CACHE_HOME" not in os.environ:
        cache = tempfile.mkdtemp(prefix="kit-render-fontconfig-")
        os.environ["XDG_CACHE_HOME"] = cache
    try:
        # 미리 적재하고, 바깥 자원 없는 고정 문서를 한 번 렌더링해 첫 렌더링 때 불리는 모듈(글꼴
        # 부분집합·PDF 쓰기)과 fontconfig 캐시까지 채워 둔다. 실패는 자식의 `main()` 이 같은 이유로
        # 다시 겪고 답한다(`unavailable` 등).
        with contextlib.suppress(Exception):
            from weasyprint import HTML

            HTML(string="<p>가A1</p>", base_url=None).write_pdf()
        return _serve_loop(control)
    finally:
        if cache is not None:
            shutil.rmtree(cache, ignore_errors=True)


def _serve_loop(
    control: Any,
) -> int:  # Any: socket.socket (모듈 머리에서 socket 을 import 하지 않는다)
    import selectors
    import signal
    import socket

    wake_r, wake_w = os.pipe()
    os.set_blocking(wake_w, False)
    signal.set_wakeup_fd(wake_w)
    signal.signal(signal.SIGCHLD, lambda signum, frame: None)
    status: dict[int, int] = {}
    selector = selectors.DefaultSelector()
    selector.register(control, selectors.EVENT_READ)
    selector.register(wake_r, selectors.EVENT_READ)

    def report(fd: int, line: str) -> None:
        with contextlib.suppress(OSError):  # 부모가 이미 관을 닫았다
            os.write(fd, line.encode("ascii"))

    def reap() -> None:
        while status:
            try:
                pid, code, usage = os.wait4(-1, os.WNOHANG)
            except ChildProcessError:
                return
            if pid == 0:
                return
            fd = status.pop(pid, None)
            if fd is not None:
                cpu = usage.ru_utime + usage.ru_stime
                report(fd, f"{os.waitstatus_to_exitcode(code)} {cpu:.6f}\n")
                os.close(fd)

    while True:
        for key, _ in selector.select():
            if key.fileobj == wake_r:
                os.read(wake_r, 512)
                reap()
                continue
            try:
                message, fds, _flags, _addr = socket.recv_fds(control, 16, 3)
            except OSError:
                message, fds = b"", []
            if not message:  # 부모가 끝났다 — 도는 자식은 제 한도 안에서 끝난다
                return EXIT_OK
            if len(fds) != 3:
                for fd in fds:
                    os.close(fd)
                continue
            stdin_fd, stdout_fd, status_fd = fds
            pid = os.fork()
            if pid == 0:
                _run_forked(stdin_fd, stdout_fd)
            os.close(stdin_fd)
            os.close(stdout_fd)
            status[pid] = status_fd
            report(status_fd, f"{pid}\n")
            reap()  # 아주 빨리 끝난 자식의 SIGCHLD 가 등록 전에 왔을 수 있다


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--serve":
        sys.exit(serve(int(sys.argv[2])))
    sys.exit(main())
