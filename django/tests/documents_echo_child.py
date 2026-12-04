"""문서 렌더러 자식의 가짜 — 감독자(`documents.render`)의 시간·메모리·출력 규칙을 가볍게 시험한다.

받은 HTML 을 그대로 PDF 흉내 바이트 뒤에 붙여 돌려준다(시험이 어떤 HTML 이 갔는지 본다). HTML 본문에
`MODE:<이름>` 이 있으면 그 모양으로 어긋난다: sleep(멈춤 — 손자 프로세스를 남긴다) · crash(신호로
죽음) · fail(ok=false) · memory(주소 공간 상한 아래서 큰 할당) · fonts(허용 밖 글꼴 보고) ·
nofonts · junk(머리 없는 출력) · notpdf(PDF 아님) · huge(PDF 가 너무 큼).
`PIDFILE:<경로>` 가 있으면 손자 프로세스 pid 를 거기 쓴다.
"""

import json
import os
import re
import resource
import signal
import subprocess
import sys
import time

payload = json.loads(sys.stdin.buffer.read())
html: str = payload["html"]
mode = (re.search(r"MODE:(\w+)", html) or [None, ""])[1]
out = sys.stdout.buffer


def minimal_pdf(content: bytes) -> bytes:
    """한 쪽짜리 읽을 수 있는 PDF — 쪽 내용 스트림이 `content`(HTML 흉내)다. 완료본 합치기(pypdf)가
    이 바이트를 읽을 수 있어야 한다."""
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 200 200] /Contents 4 0 R >>",
        b"<< /Length %d >>\nstream\n" % len(content) + content + b"\nendstream",
    ]
    data = b"%PDF-1.4\n"
    offsets = []
    for number, body in enumerate(objects, 1):
        offsets.append(len(data))
        data += b"%d 0 obj\n" % number + body + b"\nendobj\n"
    xref = len(data)
    data += b"xref\n0 5\n0000000000 65535 f \n"
    data += b"".join(b"%010d 00000 n \n" % offset for offset in offsets)
    data += b"trailer\n<< /Size 5 /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % xref
    return data


def answer(header: object, body: bytes = b"") -> None:
    out.write(json.dumps(header).encode() + b"\n" + body)
    out.flush()


if mode == "sleep":
    child = subprocess.Popen(["sleep", "60"])
    pidfile = re.search(r"PIDFILE:([^\s<]+)", html)
    if pidfile:
        with open(pidfile.group(1), "w") as handle:
            handle.write(str(child.pid))
    # wait-allow — 멈춘 자식 흉내(부모가 시간 한도로 죽인다)
    time.sleep(60)
elif mode == "crash":
    os.kill(os.getpid(), signal.SIGSEGV)
elif mode == "fail":
    answer({"ok": False, "reason": "render_error"})
    sys.exit(3)
elif mode == "memory":
    limit = payload["memory_mb"] * 1024 * 1024
    resource.setrlimit(resource.RLIMIT_AS, (limit, limit))
    try:
        bytearray(limit * 2)
    except MemoryError:
        answer({"ok": False, "reason": "memory"})
        sys.exit(3)
elif mode == "junk":
    out.write(b"not json at all")
    out.flush()
    sys.exit(0)
fonts = {"fonts": ["Arial"]} if mode == "fonts" else {"fonts": []} if mode == "nofonts" else {}
body = minimal_pdf(html.encode()) + b"\nFILES:" + ",".join(sorted(payload["files"])).encode()
if mode == "notpdf":
    body = b"<html>"
if mode == "huge":
    body = b"%PDF-1.4\n" + b"0" * (51 * 1024 * 1024)
answer({"ok": True, "pages": 1, "fonts": ["Pretendard"], "refused": {}} | fonts, body)
