"""문서 운영 명령 — `kit_documents retry`(번호만 받고 PDF 가 없는 문서 다시 그리기)·
`kit_documents check`(렌더러·글꼴 자체 점검). 테넌트마다 따로 돈다."""

from __future__ import annotations

from argparse import ArgumentParser

from django.core.management.base import CommandError

from sandcorp_kit.core.commands import KitCommand
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.errors import FeatureUnavailable
from sandcorp_kit.core.models import Tenant
from sandcorp_kit.documents import render, service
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

    def handle(self, *args: object, **options: object) -> None:
        if str(options["action"]) == "check":
            self._check()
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

    def _check(self) -> None:
        try:
            render.require_renderer()
            done = render.render(SAMPLE, {})
        except FeatureUnavailable as error:
            raise CommandError(str(error)) from None
        except RenderFailed as error:
            raise CommandError(f"렌더링 실패: {error.reason}") from None
        self.stdout.write(f"정상: 글꼴 {', '.join(done.fonts)} · {done.pages}쪽")
