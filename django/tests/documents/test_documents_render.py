"""문서 렌더링 경계 — 감독자(시간·메모리·출력·글꼴)·바깥 자원 정책·실제 WeasyPrint 결과.

design.md M10 「시험 기준」: 같은 데이터·판이면 같은 내용(글자 추출이 기준 텍스트와 같고
모든 글꼴이 내장·허용 계열·쪽 수 같음) / `file:///etc/passwd`·
`http://169.254.169.254/` → 결과에 그 내용 없음·요청 0 / 거대 표 → 시간 한도에 `render_failed`.

실제 렌더링은 자식 프로세스가 WeasyPrint 를 적재하는 데만 CPU 0.5초라 시험 본문에서 돌리지 않고
세션 fixture(시험 시작 전)에서 한 번씩 돌린다. 본문은 그 결과를 본다.
"""

from __future__ import annotations

import io
import json
import os
import signal
import socket
import subprocess
import sys
import textwrap
import threading
import time
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import date
from functools import partial
from pathlib import Path
from typing import Any, cast

import pytest
from django.conf import settings
from django.test import override_settings

from sandcorp_kit.core.errors import FeatureUnavailable
from sandcorp_kit.core.ext.errors import TestingOnly
from sandcorp_kit.documents import render, render_child
from sandcorp_kit.documents.errors import RenderFailed
from sandcorp_kit.documents.render import FileInput
from sandcorp_kit.documents.templates import build_html, find, wrap_html
from tests.documents_helpers import ECHO_COMMAND, PNG
from tests.vectors import load

weasyprint = pytest.importorskip("weasyprint")
from pypdf import PdfReader  # noqa: E402 — weasyprint 가 있어야 시험이 의미 있다

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="자식 프로세스 규칙은 POSIX")

STATIC = render.STATIC_ROOT


def with_documents(**options: object) -> Any:  # Any: override_settings 컨텍스트
    return override_settings(
        SANDCORP_KIT={
            **settings.SANDCORP_KIT,
            "DOCUMENTS": {
                **cast(dict[str, object], settings.SANDCORP_KIT.get("DOCUMENTS", {})),
                **options,
            },
        }
    )


def pdf_text(pdf: bytes) -> str:
    """쪽마다 공백을 한 칸으로 모아 줄바꿈으로 잇는다(벡터의 판정 기준)."""
    reader = PdfReader(io.BytesIO(pdf))
    return "\n".join(" ".join(page.extract_text().split()) for page in reader.pages)


# --- 감독자: 가짜 자식으로 시간·메모리·출력 규칙 ---


@pytest.fixture
def echo() -> Iterator[None]:
    with render.use_command(ECHO_COMMAND):
        yield


def attempt(body: str, files: dict[str, FileInput] | None = None) -> render.Rendered:
    return render.render(wrap_html(f"<p>{body}</p>", title="t"), files or {})


def test_supervisor_returns_pdf_pages_fonts(echo: None) -> None:
    done = attempt("정상")
    assert done.pdf.startswith(b"%PDF-") and "정상" in done.pdf.decode()
    assert (done.pages, done.fonts, dict(done.refused)) == (1, ("Pretendard",), {})


@pytest.mark.parametrize(
    ("mode", "reason"),
    [
        ("crash", "crashed"),
        ("fail", "render_error"),
        ("junk", "output"),
        ("notpdf", "output"),
        ("huge", "output"),
        ("fonts", "font_fallback"),
        ("nofonts", "font_fallback"),
    ],
)
def test_supervisor_maps_every_failure_to_render_failed(echo: None, mode: str, reason: str) -> None:
    with pytest.raises(RenderFailed) as failed:
        attempt(f"MODE:{mode} 고객 비밀")
    assert failed.value.code == "render_failed" and failed.value.extra == {"reason": reason}
    assert "고객 비밀" not in str(failed.value)  # 내용을 싣지 않는다


def test_supervisor_memory_limit_is_passed_to_the_child(echo: None) -> None:
    with with_documents(RENDER_MEMORY_MB=96), pytest.raises(RenderFailed) as failed:
        attempt("MODE:memory")
    assert failed.value.reason == "memory"


def alive(pid: int) -> bool:
    try:
        state = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0]
    except OSError:
        return False
    return state != "Z"  # 죽었지만 거두지 않은 프로세스는 산 것이 아니다


@pytest.mark.skipif(not Path("/proc/self/stat").exists(), reason="/proc 이 필요하다")
def test_supervisor_kills_the_whole_process_group_on_timeout(echo: None, tmp_path: Path) -> None:
    pidfile = tmp_path / "grandchild.pid"
    with with_documents(RENDER_TIMEOUT=1), pytest.raises(RenderFailed) as failed:
        attempt(f"MODE:sleep PIDFILE:{pidfile}")
    assert failed.value.reason == "timeout"
    assert not alive(int(pidfile.read_text()))  # 자식이 낳은 프로세스도 같이 죽는다


def test_supervisor_without_command_is_unavailable() -> None:
    with render.use_command(["/nonexistent/renderer"]), pytest.raises(RenderFailed) as failed:
        attempt("x")
    assert failed.value.reason == "unavailable"


def test_child_gets_no_secrets_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DJANGO_SECRET_KEY", "s3cr3t")
    monkeypatch.setenv("KIT_KEY_ENCRYPTION_KEY", "s3cr3t")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "s3cr3t")
    env = render._env()
    assert "s3cr3t" not in " ".join(env.values()) and "PATH" in env


def test_use_command_is_testing_only() -> None:
    with (
        override_settings(SANDCORP_KIT={**settings.SANDCORP_KIT, "TESTING": False}),
        pytest.raises(TestingOnly),
        render.use_command(ECHO_COMMAND),
    ):
        pass


def test_limits_default_and_configured() -> None:
    assert (render.limits().timeout, render.limits().memory_mb) == (30.0, 512)
    with with_documents(RENDER_TIMEOUT=5, RENDER_MEMORY_MB=64, ALLOWED_FONTS=["Noto Sans KR"]):
        got = render.limits()
    assert (got.timeout, got.memory_mb, got.allowed_fonts) == (5.0, 64, ("Noto Sans KR",))


@pytest.mark.parametrize(
    ("family", "ok"),
    [
        ("Pretendard", True),
        ("Pretendard Variable", True),
        ("Noto Sans KR", True),
        ("NotoSansKR-Bold", True),
        ("Arial", False),
        ("DejaVu Sans", False),
        ("", False),
    ],
)
def test_font_allowlist(family: str, ok: bool) -> None:
    assert render.font_allowed(family, render.DEFAULT_ALLOWED_FONTS) is ok


def test_require_renderer_reports_missing_weasyprint(monkeypatch: pytest.MonkeyPatch) -> None:
    render.require_renderer()  # 이 환경에는 있다
    real = subprocess.run
    monkeypatch.setattr(
        "sandcorp_kit.documents.render.subprocess.run",
        lambda argv, **kw: real([sys.executable, "-I", "-c", "import no_such_module"], **kw),
    )
    with pytest.raises(FeatureUnavailable):
        render.require_renderer()


# --- 바깥 자원 정책(자식의 순수 함수) ---


@pytest.fixture
def static_root(tmp_path: Path) -> Path:
    root = tmp_path / "static"
    (root / "fonts").mkdir(parents=True)
    (root / "fonts" / "a.otf").write_bytes(b"font")
    (root / "logo.png").write_bytes(PNG)
    (root / "note.txt").write_text("text")
    outside = tmp_path / "secret.png"
    outside.write_bytes(PNG)
    (root / "link.png").symlink_to(outside)
    (root / "dir.png").mkdir()
    return root


@pytest.mark.parametrize(
    ("url", "type_"),
    [
        ("kit-static:fonts/a.otf", "font/otf"),
        ("kit-static:/fonts/a.otf", "font/otf"),
        ("kit-static:fonts/../logo.png", "image/png"),
        ("kit-static:fonts/%61.otf", "font/otf"),
    ],
)
def test_static_allows_files_inside_the_static_folder(
    static_root: Path, url: str, type_: str
) -> None:
    path, got = render_child.static_file(url, str(static_root))
    assert (
        got == type_ and Path(path).is_file() and Path(path).is_relative_to(static_root.resolve())
    )


@pytest.mark.parametrize(
    "url",
    [
        "kit-static:",
        "kit-static:../secret.png",
        "kit-static:fonts/../../secret.png",
        "kit-static:%2e%2e/secret.png",
        "kit-static:..%2fsecret.png",
        "kit-static:fonts\\..\\..\\secret.png",
        "kit-static:link.png",  # 폴더 밖을 가리키는 심볼릭 링크
        "kit-static:dir.png",  # 파일이 아님
        "kit-static:note.txt",  # 허용 형식 아님
        "kit-static:missing.png",
        "kit-static:fonts/a.otf\x00.png",
        "kit-static:/etc/passwd",
    ],
)
def test_static_refuses_escapes_and_other_kinds(static_root: Path, url: str) -> None:
    with pytest.raises(render_child.Refusal) as refused:
        render_child.static_file(url, str(static_root))
    assert refused.value.reason == "static"


FILE_ID = "01HZX3K9M2Q4R5S6T7V8W9XYZ0"
GIVEN = {
    FILE_ID: {"content_type": "image/png", "b64": "iVBORw0KGgo="},
    "0" * 26: {"content_type": "application/pdf", "b64": "JVBERg=="},
    "1" * 26: {"content_type": "image/png", "b64": "!!not base64!!"},
}


def test_stored_file_gives_only_what_the_parent_handed_over() -> None:
    assert render_child.stored_file(f"kit-file:{FILE_ID}", GIVEN) == (
        b"\x89PNG\r\n\x1a\n",
        "image/png",
    )
    for ident in ("Z" * 26, "0" * 26, "1" * 26, "short", FILE_ID.lower(), f"{FILE_ID}/../x"):
        with pytest.raises(render_child.Refusal) as refused:
            render_child.stored_file(f"kit-file:{ident}", GIVEN)
        assert refused.value.reason == "file"


@pytest.mark.parametrize(
    ("url", "reason"),
    [
        ("file:///etc/passwd", "file"),
        ("FILE:///etc/passwd", "file"),
        ("http://169.254.169.254/latest/meta-data/", "http"),
        ("https://example.com/a.png", "https"),
        ("//example.com/a.png", "relative"),
        ("data:image/png;base64,iVBORw0KGgo=", "data"),
        ("ftp://example.com/a.png", "ftp"),
        ("gopher://example.com/", "gopher"),
        ("javascript:alert(1)", "javascript"),
        ("a.png", "relative"),
        ("../a.png", "relative"),
        ("", "relative"),
    ],
)
def test_resolve_refuses_every_other_scheme(url: str, reason: str) -> None:
    with pytest.raises(render_child.Refusal) as refused:
        render_child.resolve(url, str(STATIC), GIVEN)
    assert refused.value.reason == reason


def test_resolve_allows_the_two_schemes(static_root: Path) -> None:
    assert render_child.resolve("kit-static:logo.png", str(static_root), {})[1] == "image/png"
    assert render_child.resolve("KIT-FILE:" + FILE_ID, str(static_root), GIVEN)[1] == "image/png"


def test_builtin_fonts_are_in_the_static_folder() -> None:
    for name in ("Pretendard-Regular.otf", "Pretendard-Bold.otf"):
        assert render_child.static_file(f"kit-static:fonts/{name}", str(STATIC))[1] == "font/otf"


def test_set_limits_stops_allocation_and_blocks_sockets() -> None:
    """한도는 자식 프로세스에서만 건다 — 이 시험 프로세스를 묶지 않도록 따로 띄운다."""
    code = textwrap.dedent(
        """
        import json, sys
        from sandcorp_kit.documents import render_child as c
        c.set_limits(200, 5)
        c.block_network()
        out = {}
        try:
            bytearray(600 * 1024 * 1024)
        except MemoryError:
            out["memory"] = True
        import socket
        for call in (lambda: socket.socket(), lambda: socket.create_connection(("127.0.0.1", 9)),
                     lambda: socket.getaddrinfo("example.com", 80)):
            try:
                call()
            except OSError:
                out["net"] = out.get("net", 0) + 1
        print(json.dumps(out))
        """
    )
    done = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=True, timeout=20,
        env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
    )  # fmt: skip
    assert json.loads(done.stdout) == {"memory": True, "net": 3}


# --- 실제 렌더링(세션 fixture 에서 한 번씩) ---


def vector_case(name: str, file: str = "documents/render.json") -> dict[str, Any]:
    return next(c for c in load(file)["cases"] if c["name"] == name)


def draw(case: dict[str, Any]) -> render.Rendered:
    html = build_html(
        find(case["template"]),
        case["data"],
        number=case["number"],
        issued=date.fromisoformat(case["date"]),
    )
    return render.render(html, {})


RENDER_CASES = [c["name"] for c in load("documents/render.json")["cases"]]


def draw_body(body: str) -> render.Rendered:
    return render.render(wrap_html(body, title="t"), {})


def _concurrently(
    jobs: dict[str, Callable[[], render.Rendered]],
) -> dict[str, render.Rendered]:
    """독립된 자식 렌더링(서브프로세스 — 시작·글꼴 읽기에 각각 1초 안팎)을 겹쳐 돌린다.
    세션 준비물을 만드는 것뿐이라 시험 본문·판정은 그대로다."""
    with ThreadPoolExecutor(max_workers=4) as pool:
        futures = {name: pool.submit(job) for name, job in jobs.items()}
        return {name: future.result() for name, future in futures.items()}


@pytest.fixture(scope="session")
def drawn() -> dict[str, render.Rendered]:
    """벡터 사례마다 한 번씩(시험 본문의 CPU 한도에 들지 않는다). `FRESH` 는 첫 사례를 렌더링마다
    새로 띄우는 자식(`python -I render_child.py`)으로 — 미리 띄운 렌더러와 같은 결과인지 본다."""
    jobs = {name: partial(draw, vector_case(name)) for name in RENDER_CASES}
    return _concurrently({**jobs, FRESH: partial(draw_fresh, vector_case(RENDER_CASES[0]))})


FRESH = "fresh-child"


def draw_fresh(case: dict[str, Any]) -> render.Rendered:
    """감독자를 거치지 않고 새 자식 프로세스에 같은 입력을 준다(부모가 주는 환경 그대로)."""
    html = build_html(
        find(case["template"]),
        case["data"],
        number=case["number"],
        issued=date.fromisoformat(case["date"]),
    )
    body = {"html": html, "static_root": str(render.STATIC_ROOT), "files": {}}
    done = subprocess.run(
        [sys.executable, "-I", str(render.CHILD)],
        input=json.dumps({**body, "memory_mb": 512, "cpu_seconds": 32}).encode(),
        capture_output=True,
        env=render._env(),
        timeout=30,
        check=True,
    )
    head, _, pdf = done.stdout.partition(b"\n")
    header = json.loads(head)
    return render.Rendered(pdf, header["pages"], tuple(header["fonts"]), header["refused"])


@pytest.mark.parametrize("name", RENDER_CASES)
def test_vector_text_pages_and_fonts(name: str, drawn: dict[str, render.Rendered]) -> None:
    expect = vector_case(name)["expect"]
    got = drawn[name]
    assert pdf_text(got.pdf) == expect["text"]
    assert (got.pages, list(got.fonts)) == (expect["pages"], expect["fonts"])
    assert dict(got.refused) == {}


@pytest.mark.parametrize("name", RENDER_CASES)
def test_every_font_is_embedded_and_allowed(name: str, drawn: dict[str, render.Rendered]) -> None:
    """`pdffonts` 대신 pypdf 로: 쪽 자원의 모든 글꼴에 파일이 들어 있고 이름이 허용 계열이다."""
    reader = PdfReader(io.BytesIO(drawn[name].pdf))
    seen: set[str] = set()
    for page in reader.pages:
        fonts = cast(Any, page["/Resources"]).get("/Font", {})
        for ref in fonts.values():
            font = ref.get_object()
            base = str(font["/BaseFont"]).lstrip("/")
            descriptor = (
                font["/DescendantFonts"][0].get_object()["/FontDescriptor"].get_object()
                if "/DescendantFonts" in font
                else font["/FontDescriptor"].get_object()
            )
            assert {"/FontFile", "/FontFile2", "/FontFile3"} & set(descriptor), base  # 내장
            assert render.font_allowed(base.split("+", 1)[-1], render.DEFAULT_ALLOWED_FONTS), base
            seen.add(base)
    assert seen


BOUNDARY = load("documents/boundary.json")
BOUNDARY_NAMES = [c["name"] for c in BOUNDARY["cases"]]


@pytest.fixture(scope="session")
def boundary() -> dict[str, render.Rendered]:
    return _concurrently(
        {case["name"]: partial(draw_body, case["body"]) for case in BOUNDARY["cases"]}
    )


@pytest.mark.parametrize("name", BOUNDARY_NAMES)
def test_hostile_resources_are_dropped_and_counted(
    name: str, boundary: dict[str, render.Rendered]
) -> None:
    expect = next(c for c in BOUNDARY["cases"] if c["name"] == name)["expect"]
    got = boundary[name]
    assert pdf_text(got.pdf) == expect["text"]  # 본문만 — 그 자원의 내용은 없다
    assert sum(got.refused.values()) >= 1  # 자식의 fetcher 가 거부했다(요청은 나가지 않는다)
    assert b"root:" not in got.pdf


@dataclass
class Probed:
    rendered: render.Rendered
    connections: int


@pytest.fixture(scope="session")
def probed() -> Probed:
    """로컬 서버 주소를 이미지로 건 문서 — 서버가 받은 연결 수를 센다."""
    with socket.socket() as server:
        server.bind(("127.0.0.1", 0))
        server.listen(5)
        server.settimeout(0.3)
        port = server.getsockname()[1]
        body = (
            f'<p>본문</p><img src="http://127.0.0.1:{port}/a.png">'
            f"<style>p {{ background: url(http://127.0.0.1:{port}/b.png); }}</style>"
        )
        done = render.render(wrap_html(body, title="t"), {})
        count = 0
        try:
            while True:
                server.accept()[0].close()
                count += 1
        except TimeoutError:
            pass
    return Probed(done, count)


def test_no_request_reaches_the_network(probed: Probed) -> None:
    assert probed.connections == 0
    assert sum(probed.rendered.refused.values()) == 2 and probed.rendered.refused["http"] == 2


@pytest.fixture(scope="session")
def with_files() -> render.Rendered:
    """`kit-file:` — 준 이미지는 들어가고, 안 준 것·PDF 는 빠진다. 허용 글꼴은 그대로."""
    body = (
        f'<p>그림</p><img src="kit-file:{FILE_ID}" width="40" height="40">'
        f'<img src="kit-file:{"0" * 26}"><img src="kit-file:{"Z" * 26}">'
    )
    files = {FILE_ID: FileInput("image/png", PNG), "0" * 26: FileInput("application/pdf", b"%PDF-")}
    return render.render(wrap_html(body, title="t"), files)


def test_given_image_is_embedded_and_others_are_dropped(with_files: render.Rendered) -> None:
    reader = PdfReader(io.BytesIO(with_files.pdf))
    assert len(reader.pages[0].images) == 1
    assert dict(with_files.refused) == {"file": 2}


@pytest.fixture(scope="session")
def giant_table() -> Watched:
    """거대 표 — 시간 한도 안에 끝나지 않으면 자식을 죽이고 `render_failed`(아래 `_watch`)."""
    return _watch(lambda pid: None, RENDER_TIMEOUT=0.7)


def test_giant_table_is_killed_at_the_time_limit(giant_table: Watched) -> None:
    assert giant_table.reason == "timeout"


# --- 미리 띄운 렌더러: 새로 띄운 자식과 같은 결과·한도·격리 ---


@pytest.mark.skipif(sys.platform != "linux", reason="미리 띄운 렌더러는 Linux 에서만 쓴다")
def test_forkserver_draws_what_a_fresh_child_draws(drawn: dict[str, render.Rendered]) -> None:
    forked, drawn_fresh = drawn[RENDER_CASES[0]], drawn[FRESH]
    assert render.forkserver_pid() is not None  # `drawn` 은 미리 띄운 렌더러로 그렸다
    assert (pdf_text(forked.pdf), forked.pages, forked.fonts, dict(forked.refused)) == (
        pdf_text(drawn_fresh.pdf),
        drawn_fresh.pages,
        drawn_fresh.fonts,
        dict(drawn_fresh.refused),
    )


def _children(pid: int | None) -> list[int]:
    path = Path(f"/proc/{pid}/task/{pid}/children")
    return [int(p) for p in path.read_text().split()] if pid and path.exists() else []


@dataclass
class Watched:
    """렌더링 중 들여다본 갈라진 자식과 결과."""

    reason: str | None
    left: list[int]  # 끝난 뒤 미리 띄운 렌더러에 남은 자식
    child: int = 0  # 아래는 미리 띄운 렌더러(Linux)일 때만
    session: int = 0
    limits: str = ""
    environ: bytes = b""


GIANT = "<table>" + "<tr><td>가</td><td>나</td><td>다</td></tr>" * 150_000 + "</table>"
# 메모리 한도(100MB)를 한 번에 넘는 큰 덩어리. 작은 객체를 수십만 번 만들다 한도에 닿는 표(GIANT)는
# 한도 뒤로 작은 객체마다 실패하는 메모리 요청을 되풀이해 렌더링이 1.4초(느린 러너 7초)나 걸렸다
# (strace: `mmap` ENOMEM 74만 번). 한 덩어리는 첫 요청에서 바로 실패한다(0.1초, 매번 같은 결과).
HUGE_TEXT = "<p>" + "a" * 30_000_000 + "</p>"


def _watch(act: Callable[[int], None], html: str = GIANT, **options: object) -> Watched:
    """`html`(기본: 거대 표)을 그리는 동안 갈라진 자식을 /proc 으로 보고(한도 뒤) `act(pid)`."""
    seen: dict[str, Any] = {}
    rendered = threading.Event()  # 렌더링이 끝났다 — 못 본 자식을 마감(8초)까지 더 찾지 않는다

    def watch() -> None:
        if sys.platform != "linux":
            return
        deadline = time.monotonic() + 8
        while not rendered.is_set() and time.monotonic() < deadline:
            for pid in _children(render.forkserver_pid()):
                try:  # 앞 렌더링의 자식이 막 끝났을 수 있다
                    limits = Path(f"/proc/{pid}/limits").read_text()
                    space = limits.split("Max address space")[1].split("\n")[0]
                    cpu = limits.split("Max cpu time")[1].split("\n")[0]
                    if "unlimited" in space or "unlimited" in cpu:
                        continue  # 아직 한도를 걸기 전(메모리 한도 다음에 CPU 한도를 건다)
                    seen.update(
                        child=pid,
                        session=os.getsid(pid),
                        limits=limits,
                        environ=Path(f"/proc/{pid}/environ").read_bytes(),
                    )
                except OSError:
                    continue
                act(pid)
                return
            # wait-allow — /proc 에 렌더러 자식이 나타나길 되묻는다
            time.sleep(0.005)

    reason: str | None = None
    # 미리 띄운 렌더러가 떠 있게 한다 — 기동이 짧은 시간 한도(0.7초) 안에 들면 자식을 못 본다.
    render.render(wrap_html("<p>가</p>", title="t"), {})
    with with_documents(**options), ThreadPoolExecutor(max_workers=1) as pool:
        watcher = pool.submit(watch)
        try:
            render.render(wrap_html(html, title="t"), {})
        except RenderFailed as failed:
            reason = failed.reason
        finally:
            rendered.set()
        watcher.result()
    return Watched(reason, left=_children(render.forkserver_pid()), **seen)


@pytest.fixture(scope="session")
def forked_watch(giant_table: Watched) -> dict[str, Watched]:
    """갈라진 자식: SIGSEGV 로 죽이기 · 시간 한도(거대 표) · 메모리 한도."""
    return {
        "crashed": _watch(lambda pid: os.kill(pid, signal.SIGSEGV), RENDER_TIMEOUT=8),
        "timeout": giant_table,
        "memory": _watch(lambda pid: None, HUGE_TEXT, RENDER_TIMEOUT=8, RENDER_MEMORY_MB=100),
    }


@pytest.mark.skipif(sys.platform != "linux", reason="미리 띄운 렌더러는 Linux 에서만 쓴다")
@pytest.mark.parametrize(
    ("case", "memory_mb", "cpu_seconds"),
    [("crashed", 512, 10), ("timeout", 512, 2)],
)
def test_forked_child_keeps_session_limits_and_environment(
    forked_watch: dict[str, Watched], case: str, memory_mb: int, cpu_seconds: int
) -> None:
    got = forked_watch[case]
    assert got.reason == case
    assert got.session == got.child  # 자기 세션·프로세스 그룹 — 그룹째 죽일 수 있다
    limits = {line[:26].strip(): line[26:].split()[:2] for line in got.limits.splitlines()[1:]}
    assert limits["Max address space"] == [str(memory_mb * 1024 * 1024)] * 2
    assert limits["Max cpu time"] == [str(cpu_seconds), str(cpu_seconds + 1)]
    assert limits["Max core file size"] == ["0", "0"]
    # 환경은 부모가 넘기는 허용 목록뿐이다(+ 렌더러만의 fontconfig 캐시 자리) — 비밀이 갈 자리가
    # 없다.
    names = {item.split(b"=", 1)[0].decode() for item in got.environ.split(b"\0") if item}
    assert "PATH" in names
    assert names <= {*render._ENV_KEEP, "PYTHONIOENCODING", "XDG_CACHE_HOME"}
    assert got.left == [] and not alive(got.child)  # 죽은 자식은 거두어졌다


@pytest.fixture(scope="session")
def forkserver_life() -> dict[str, object]:
    """렌더러가 죽으면 다음 렌더링이 새로 띄우고, 내리면(제어 소켓을 닫으면) 끝난다."""
    draw_body("<p>가</p>")
    first = render.forkserver_pid()
    assert first is not None
    os.kill(first, signal.SIGKILL)
    again = draw_body("<p>나</p>")
    second = render.forkserver_pid()
    render.stop_forkserver()
    return {"first": first, "second": second, "again": again, "second_alive": alive(second or 0)}


@pytest.mark.skipif(sys.platform != "linux", reason="미리 띄운 렌더러는 Linux 에서만 쓴다")
def test_forkserver_restarts_after_dying_and_stops_when_closed(
    forkserver_life: dict[str, object],
) -> None:
    again = cast(render.Rendered, forkserver_life["again"])
    assert pdf_text(again.pdf).startswith("나")
    assert forkserver_life["second"] not in (None, forkserver_life["first"])
    assert forkserver_life["second_alive"] is False


@pytest.mark.skipif(sys.platform != "linux", reason="미리 띄운 렌더러는 Linux 에서만 쓴다")
def test_forked_child_stops_at_the_memory_limit(forked_watch: dict[str, Watched]) -> None:
    """메모리 한도(100MB)보다 큰 덩어리는 한도에서 멈추고 `memory` 로 답한다(한 덩어리라 첫 요청에서
    바로 MemoryError — 로컬 9번, CI 4칸 모두 `memory`)."""
    got = forked_watch["memory"]
    assert got.reason == "memory"
    assert got.left == []
