"""`manage.py kit_check [--health] [--deploy] [--demo]` — 배포 뒤 점검(M0.1·M14).

기본: 공통 해석 경계 ①–⑤를 설정 바인딩 전부에
(system check `kit_core.E151`·`E152` 와 같은 함수),
DB 테넌트 바인딩 전부(①–⑤·② — `bindings.binding_problems`)와 미확정 기록이 가리키는 계정 `ID`
가 설정에 있는지, 앱의 준비 검사(`/readyz` 와 같은 것). 문제가 있으면 줄마다 쓰고 종료 1.
네트워크를 부르지 않는다.
`--deploy`: 그 위에 배포 점검(`core.deploy` — DEBUG·SECRET·서명 키·암호화 키·TLS·백업·감시 설정).
`--demo`: 공개 데모 점검(`core.deploy.demo_findings` — fake 아닌 어댑터·실제 키·실제 수신 번호).
`--health`: 그 위에 어댑터 health(`core.ext.health` 규칙) — `down` 만 실패,
`degraded`·`unknown` 은 경고.
"""

from argparse import ArgumentParser

from django.core.management.base import CommandError

from sandcorp_kit.core import deploy
from sandcorp_kit.core.commands import KitCommand
from sandcorp_kit.core.ext import bindings, boundary, health
from sandcorp_kit.core.ext.adapter import HealthStatus
from sandcorp_kit.core.readiness import readiness_checks

IDS = {"structure": "kit_core.E151", "policy": "kit_core.E152"}


class Command(KitCommand):
    help = "배포 점검: 자리 바인딩 ①–⑤(기본), --health 로 어댑터 health"

    def add_arguments(self, parser: ArgumentParser) -> None:
        parser.add_argument("--health", action="store_true", help="어댑터 health 를 부른다")
        parser.add_argument(
            "--demo", action="store_true", help="공개 데모 점검(가짜 데이터만 있는가)"
        )
        parser.add_argument(
            "--deploy", action="store_true", help="배포 점검(DEBUG·키·TLS·백업·감시 설정)"
        )

    def handle(self, *args: object, **options: object) -> None:
        failures: list[str] = []
        if options.get("deploy"):
            failures.extend(self._deploy())
        if options.get("demo"):
            failures.extend(self._demo())
        for problem in boundary.problems():
            line = f"{IDS[problem.kind]} {problem.slot or '-'}: {problem.message}"
            failures.append(line)
            self.stderr.write(line)
        for found in bindings.binding_problems():
            line = f"{IDS[found.kind]} {found.slot} [{found.tenant}]: {found.message}"
            failures.append(line)
            self.stderr.write(line)
        failures.extend(self._readiness())
        if options.get("health"):
            failures.extend(self._health())
        if failures:
            raise CommandError(f"kit_check 실패 {len(failures)}건")
        self.stdout.write("kit_check: 문제 없음")

    def _deploy(self) -> list[str]:
        failures: list[str] = []
        for found in [*deploy.findings(), *deploy.template_findings()]:
            line = f"배포 {found.name}: {found.message}"
            if found.warning:
                self.stderr.write(f"경고: {line}")
            else:
                failures.append(line)
                self.stderr.write(line)
        return failures

    def _demo(self) -> list[str]:
        failures: list[str] = []
        for found in deploy.demo_findings():
            line = f"데모 {found.name}: {found.message}"
            failures.append(line)
            self.stderr.write(line)
        return failures

    def _readiness(self) -> list[str]:
        """앱이 `/readyz` 에 얹은 준비 검사 — 파기 재적용이 밀렸으면 배포를 막는다."""
        failures: list[str] = []
        for name, check in readiness_checks().items():
            try:
                state = check()
            except Exception as error:
                state = f"error:{type(error).__name__}"
            if state != "ok":
                line = f"준비 {name}: {state}"
                failures.append(line)
                self.stderr.write(line)
        return failures

    def _health(self) -> list[str]:
        failures: list[str] = []
        self.stdout.write("slot\tadapter\taccount\tstatus\tdetail")
        for found in health.run(health.targets()):
            status = found.health.status
            line = "\t".join(
                [found.slot, found.adapter, found.alias, status.value, found.health.detail or "-"]
            )
            self.stdout.write(line)
            if status is HealthStatus.DOWN:
                failures.append(line)
            elif status is not HealthStatus.OK:
                self.stderr.write(f"경고: {line}")
        return failures
