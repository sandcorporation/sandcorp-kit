"""문서 운영 명령 — `retry`(번호만 받고 PDF 가 없는 문서 다시 그리기)·`check`(렌더러·글꼴
자체 점검)·`verify <파일>`(서명 완료본 증거 검증)·`sweep`(서명 뒷정리). 테넌트마다 따로 돈다."""

from __future__ import annotations

from argparse import ArgumentParser
from pathlib import Path

from django.core.management.base import CommandError

from sandcorp_kit.core.commands import KitCommand
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.errors import FeatureUnavailable
from sandcorp_kit.core.models import Tenant
from sandcorp_kit.documents import render, service, signing, verify
from sandcorp_kit.documents.errors import RenderFailed

SAMPLE = (
    '<!doctype html><html><head><meta charset="utf-8"><style>'
    '@font-face { font-family: "Pretendard"; src: url("kit-static:fonts/Pretendard-Regular.otf"); }'
    'body { font-family: "Pretendard"; }</style></head><body>문서 점검</body></html>'
)


class Command(KitCommand):
    help = "문서 PDF 다시 그리기·렌더러 점검"

    def add_arguments(self, parser: ArgumentParser) -> None:
        sub = parser.add_subparsers(dest="action", required=True)
        again = sub.add_parser("retry", help="PDF 가 없는 draft 문서를 다시 그린다")
        again.add_argument("--tenant", default="", help="테넌트 slug(없으면 모두)")
        again.add_argument("--force", action="store_true", help="자동 재시도 상한을 넘은 것도")
        sub.add_parser("check", help="렌더러가 도는지, 내장 글꼴만 쓰이는지 본다")
        proof = sub.add_parser("verify", help="서명 완료본이 기록과 같은지 검사한다")
        proof.add_argument("file", help="완료본 PDF 경로")
        proof.add_argument("--request", default="", help="서명 요청 id(없으면 파일 해시로 찾는다)")
        proof.add_argument("--tenant", default="", help="테넌트 slug(없으면 모두)")
        clean = sub.add_parser("sweep", help="서명 뒷정리 — 만료·완료본·교부·알림 본문 비우기")
        clean.add_argument("--tenant", default="", help="테넌트 slug(없으면 모두)")

    def handle(self, *args: object, **options: object) -> None:
        action = str(options["action"])
        if action == "check":
            self._check()
            return
        if action == "verify":
            self._verify(options)
            return
        if action == "sweep":
            self._sweep(str(options.get("tenant") or ""))
            return
        slug = str(options.get("tenant") or "")
        found = Tenant.objects.order_by("pk")
        for tenant in found.filter(slug=slug) if slug else found:
            with with_tenant(tenant):
                report = service.retry_pending(force=bool(options.get("force")))
            self.stdout.write(
                f"{tenant.slug}: 확인 {report.checked} 발행 {report.issued} "
                f"실패 {report.failed} 상한 초과 {report.stuck}"
            )

    def _verify(self, options: dict[str, object]) -> None:
        try:
            data = Path(str(options["file"])).read_bytes()
        except OSError:
            raise CommandError("파일을 읽을 수 없다") from None
        report = verify.verify(
            data,
            request_id=str(options.get("request") or ""),
            tenant_slug=str(options.get("tenant") or ""),
        )
        for line in report.lines():
            self.stdout.write(line)
        if not report.ok:
            raise CommandError("서명 증거 검증 실패", returncode=1)

    def _sweep(self, slug: str) -> None:
        found = Tenant.objects.order_by("pk")
        for tenant in found.filter(slug=slug) if slug else found:
            with with_tenant(tenant):
                done = signing.sweep()
            self.stdout.write(
                f"{tenant.slug}: 만료 {done.expired} 완료본 {done.completed} 교부 {done.delivered} "
                f"비움 {done.scrubbed} 상한 초과 {done.stuck}"
            )

    def _check(self) -> None:
        try:
            render.require_renderer()
            done = render.render(SAMPLE, {})
        except FeatureUnavailable as error:
            raise CommandError(str(error)) from None
        except RenderFailed as error:
            raise CommandError(f"렌더링 실패: {error.reason}") from None
        self.stdout.write(f"정상: 글꼴 {', '.join(done.fonts)} · {done.pages}쪽")
