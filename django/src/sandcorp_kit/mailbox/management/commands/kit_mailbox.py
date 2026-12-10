"""메일함 운영 명령 — `kit_mailbox status`·`disconnect <연결 id>`·`poll <연결 id> <폴더> [--ack]`.

테넌트마다 따로 돈다(`--tenant <slug>`, 단일 모드는 생략). 토큰·client secret 은 찍지 않는다.

검토 환경 전용(`DEBUG`·`DEMO_MODE`·`ALLOW_FAKE` 가 켜진 곳에서만): `fake-server`(가짜 공급자 서버
띄우기)·`fake-put`(메일 넣기)·`fake-show`(폴더·스레드·머리)·`fake-revoke`(토큰 철회)·
`fake-gap --days N`(끊긴 기간)·`fake-timeout`(다음 보내기 시간 초과).
"""

from __future__ import annotations

import contextlib
from argparse import ArgumentParser
from datetime import datetime, timedelta
from pathlib import Path
from typing import cast

from django.core.management.base import CommandError

from sandcorp_kit.core.commands import KitCommand
from sandcorp_kit.core.conf import tenancy
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.errors import KitError, NotFound
from sandcorp_kit.core.models import Tenant
from sandcorp_kit.core.ops import system_principal
from sandcorp_kit.mailbox import conf, service
from sandcorp_kit.mailbox.fake_server import CONTROL, Control
from sandcorp_kit.mailbox.models import MailConnection
from sandcorp_kit.mailbox.testing import RECORDED

FAKE_ACTIONS = ("fake-server", "fake-put", "fake-show", "fake-revoke", "fake-gap", "fake-timeout")
DEFAULT_PORT = 8811


def _header_pairs(given: list[str]) -> list[list[str]]:
    """`--header 이름:값` 들 → `[이름, 값]` 목록(순서 유지, 값 앞 공백 하나는 뗀다)."""
    pairs: list[list[str]] = []
    for text in given:
        name, colon, value = text.partition(":")
        if not colon or not name.strip():
            raise CommandError(f"--header 는 이름:값 꼴이어야 한다: {text}")
        pairs.append([name.strip(), value[1:] if value.startswith(" ") else value])
    return pairs


def _recorded_dir(given: str) -> Path:
    """공급자 응답 고정본 자리 — 주지 않으면 패키지에 실린 것(`testing.RECORDED`)."""
    return Path(given) if given else RECORDED


class Command(KitCommand):
    help = (
        "메일함 연결: status · disconnect <연결 id> · poll <연결 id> <폴더> [--ack] (--tenant) / "
        "검토 환경: fake-server · fake-put · fake-show · fake-revoke · fake-gap · fake-timeout"
    )

    def add_arguments(self, parser: ArgumentParser) -> None:
        sub = parser.add_subparsers(dest="action", required=True)
        status = sub.add_parser("status", help="연결 목록과 상태")
        status.add_argument("--tenant", default="", help="테넌트 slug")
        disconnect = sub.add_parser("disconnect", help="연결 끊기(토큰 지움, Google 은 철회도)")
        disconnect.add_argument("connection", help="연결 id")
        disconnect.add_argument("--tenant", default="", help="테넌트 slug")
        poll = sub.add_parser("poll", help="폴더의 새 메일 머리를 한 번 받는다")
        poll.add_argument("connection", help="연결 id")
        poll.add_argument("folder", help="폴더 id")
        poll.add_argument("--ack", action="store_true", help="받은 시작점을 쓴다(없으면 읽기만)")
        poll.add_argument("--tenant", default="", help="테넌트 slug")

        server = sub.add_parser("fake-server", help="가짜 공급자 서버를 띄운다(검토 환경)")
        server.add_argument("--host", default="127.0.0.1")
        server.add_argument("--port", type=int, default=DEFAULT_PORT)
        server.add_argument(
            "--recorded", default="", help="응답 고정본 폴더(기본: 패키지에 실린 것)"
        )
        put = sub.add_parser("fake-put", help="가짜 서버의 계정에 메일 한 통을 넣는다")
        put.add_argument("account", help="계정 키 또는 주소")
        put.add_argument("--kind", choices=("mail", "dsn", "sent"), default="mail")
        put.add_argument("--folder", default="", help="폴더 id(기본 받은편지함)")
        put.add_argument("--folder-name", default="", help="폴더를 처음 만들 때의 표시 이름")
        put.add_argument("--parent", default="", help="폴더를 처음 만들 때의 상위 폴더 id")
        put.add_argument("--folder-kind", default="", help="폴더를 처음 만들 때의 종류(예: inbox)")
        put.add_argument("--message-id", default="")
        put.add_argument("--at", default="", help="받은·보낸 시각(ISO, 시간대 포함 — 기본 지금)")
        put.add_argument("--from", dest="sender", default="")
        put.add_argument("--to", action="append", default=[])
        put.add_argument("--subject", default="")
        put.add_argument("--in-reply-to", default="")
        put.add_argument("--conversation", default="")
        put.add_argument("--sender-name", default="", help="보낸 이의 표시 이름")
        put.add_argument(
            "--header", action="append", default=[], help="더할 머리 이름:값(여러 번, 순서 유지)"
        )
        show = sub.add_parser("fake-show", help="가짜 서버의 폴더·스레드·메일 머리")
        revoke = sub.add_parser("fake-revoke", help="그 계정에 내준 갱신 토큰을 거둔다")
        revoke.add_argument("account", help="계정 키 또는 주소")
        gap = sub.add_parser("fake-gap", help="끊긴 기간 — 시작점이 만료된 것처럼 N일 당긴다")
        gap.add_argument("--days", type=int, required=True)
        gap.add_argument("--tenant", default="", help="테넌트 slug")
        timeout = sub.add_parser("fake-timeout", help="다음 보내기를 요청 뒤 응답 없이 끊는다")
        for found in (put, show, revoke, gap, timeout):
            found.add_argument("--server", default="", help="가짜 서버 주소(기본: ENDPOINTS)")

    def handle(self, *args: object, **options: object) -> None:
        action = str(options["action"])
        if action in FAKE_ACTIONS and not conf.fake_allowed():
            raise CommandError("검토 환경 명령은 DEBUG·DEMO_MODE·ALLOW_FAKE 가 켜진 곳에서만 쓴다")
        if action == "fake-server":
            self._fake_server(options)
            return
        if action in FAKE_ACTIONS and action != "fake-gap":
            self._fake(action, options)
            return
        slug = str(options["tenant"])
        if not slug and tenancy() == "multi":
            raise CommandError("--tenant <slug> 가 필요하다")
        scope: contextlib.AbstractContextManager[object] = contextlib.nullcontext()
        if slug:
            try:
                scope = with_tenant(Tenant.objects.get(slug=slug))
            except Tenant.DoesNotExist:
                raise CommandError(f"없는 테넌트: {slug}") from None
        with scope:
            if action == "status":
                self._status()
            elif action == "poll":
                self._poll(str(options["connection"]), str(options["folder"]), bool(options["ack"]))
            elif action == "fake-gap":
                self._fake_gap(int(cast(int, options["days"])), str(options["server"]))
            else:
                self._disconnect(str(options["connection"]))

    def _status(self) -> None:
        for row in MailConnection.objects.order_by("connected_at", "pk"):
            reason = f" {row.reason}" if row.reason else ""
            self.stdout.write(f"{row.pk} {row.provider} {row.address} {row.status}{reason}")

    def _disconnect(self, connection_id: str) -> None:
        who = system_principal("cli:kit_mailbox", "cli")
        line = service.disconnect(who, connection_id)
        self.stdout.write(f"{line.pk} {line.status}")

    def _poll(self, connection_id: str, folder: str, ack: bool) -> None:
        """조회 한 번 — `ensure_access`·오류 가름을 그대로 거친다. 머리 한 줄씩(`공급자 id
        Message-ID 받은 시각 보낸 이`), 끝줄 `<n> items truncated=<true|false>`. `--ack` 가 없으면
        시작점은 그대로라 같은 메일을 다시 받는다."""
        line = MailConnection.objects.filter(pk=connection_id).first()
        if line is None:
            raise NotFound(f"연결 {connection_id} 이(가) 없다")  # 다른 테넌트 줄도 같다
        page = service.delta(line, folder)
        for head in page.items:
            received = head.received_at.isoformat() if head.received_at else "-"
            self.stdout.write(f"{head.id} {head.message_id} {received} {head.sender}")
        self.stdout.write(f"{len(page.items)} items truncated={str(page.truncated).lower()}")
        if ack:
            service.ack_delta(line, folder, page.cursor)
            self.stdout.write("acked")

    # --- 검토 환경 ---

    def _fake_server(self, options: dict[str, object]) -> None:
        from sandcorp_kit.mailbox.fake_server import FakeServer, serve

        host, port = str(options["host"]), int(cast(int, options["port"]))
        server = serve(FakeServer(_recorded_dir(str(options["recorded"]))), host, port)
        base = f"http://{host}:{server.server_address[1]}"
        self.stdout.write(f"fake-server {base}")
        self.stdout.flush()
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            server.server_close()

    @staticmethod
    def _control(options: dict[str, object]) -> Control:
        given = str(options.get("server") or "")
        return Control(f"{given.rstrip('/')}/{CONTROL}" if given else None)

    def _fake(self, action: str, options: dict[str, object]) -> None:
        control = self._control(options)
        try:
            if action == "fake-put":
                payload = {
                    "account": options["account"],
                    "kind": options["kind"],
                    "folder": options["folder"],
                    "folder_name": options["folder_name"],
                    "parent": options["parent"],
                    "folder_kind": options["folder_kind"],
                    "message_id": options["message_id"],
                    "at": options["at"],
                    "sender": options["sender"],
                    "to": options["to"],
                    "subject": options["subject"],
                    "in_reply_to": options["in_reply_to"],
                    "conversation_id": options["conversation"],
                    "sender_name": options["sender_name"],
                    "headers": _header_pairs(cast(list[str], options["header"])),
                }
                found = control.call("POST", "/put", payload)
                self.stdout.write(f"put {found['id']}")
            elif action == "fake-show":
                self._show(control.call("GET", "/show"))
            elif action == "fake-revoke":
                control.call("POST", "/revoke", {"account": options["account"]})
                self.stdout.write(f"revoked {options['account']}")
            else:  # fake-timeout
                control.call("POST", "/timeout")
                self.stdout.write("timeout armed")
        except KitError as error:
            raise CommandError(str(error)) from error

    def _show(self, state: dict[str, object]) -> None:
        """계정마다 한 줄 머리, 그 아래 `폴더 스레드 id Message-ID 시각 보낸이` 한 줄씩."""
        accounts = cast(dict[str, dict[str, object]], state["accounts"])
        for key, found in accounts.items():
            refreshable = "refreshable" if found["refreshable"] else "no-refresh-token"
            self.stdout.write(f"{key} {found['provider']} {found['address']} {refreshable}")
            folders = cast(dict[str, dict[str, object]], found["folders"])
            for folder_id, folder in folders.items():
                threads = cast(dict[str, list[dict[str, object]]], folder["threads"])
                for thread, mails in threads.items():
                    for head in mails:
                        self.stdout.write(
                            f"  {folder_id} {thread} {head['id']} {head['message_id']} "
                            f"{head['at']} {head['from']}"
                        )
            for head in cast(list[dict[str, object]], found["sent"]):
                self.stdout.write(
                    f"  sent {head['id']} {head['message_id']} {head['at']} {head['to']}"
                )

    def _fake_gap(self, days: int, server: str) -> None:
        """이 테넌트의 연결 줄마다 delta 시작점의 `ok_at` 을 N일 당기고(DB) 가짜 서버가 그 계정의
        이전 시작점을 모두 410 으로 만료시킨다 — 다음 `poll` 이 끊긴 기간 메움(`GAP_DAYS`·
        `truncated`)을 탄다."""
        if days <= 0:
            raise CommandError("--days 는 양의 정수")
        found = self._control({"server": server})
        moved = 0
        for line in MailConnection.objects.filter(status="connected"):
            if not line.cursors:
                continue
            shifted: dict[str, dict[str, str]] = {}
            for folder, entry in line.cursors.items():
                changed = dict(entry)
                for key in ("ok_at", "since"):
                    if changed.get(key):
                        changed[key] = (
                            datetime.fromisoformat(changed[key]) - timedelta(days=days)
                        ).isoformat()
                shifted[folder] = changed
            line.cursors = shifted
            line.save(update_fields=["cursors"])
            try:
                found.call("POST", "/expire", {"account": line.address})
            except KitError as error:
                raise CommandError(str(error)) from error
            moved += 1
        self.stdout.write(f"gap {days} days: {moved} connections")
