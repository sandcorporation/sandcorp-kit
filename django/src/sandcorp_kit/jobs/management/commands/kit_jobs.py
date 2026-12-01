"""`manage.py kit_jobs list | run <key> | history [key]` (spec/modules/jobs.md 「운영」)."""

from argparse import ArgumentParser

from django.core.management.base import CommandError

from sandcorp_kit.core import worker
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.commands import KitCommand
from sandcorp_kit.jobs import registry, runner
from sandcorp_kit.jobs.models import JobRun


class Command(KitCommand):
    help = "예약 작업: list(등록·다음 회차) / run <key>(지금 한 회차) / history [key]"

    def add_arguments(self, parser: ArgumentParser) -> None:
        parser.add_argument("action", choices=["list", "run", "history"])
        parser.add_argument("key", nargs="?", default="")
        parser.add_argument("--limit", type=int, default=20)

    def handle(self, *args: object, **options: object) -> None:
        action = str(options["action"])
        key = str(options["key"])
        if action == "list":
            at = now()
            for job in registry.all_jobs():
                upcoming = job.cron.next(at)
                self.stdout.write(
                    f"{job.key}\t{job.cron_text}\t{job.cron.tz.key}\t{job.scope}"
                    f"\tnext={upcoming.isoformat() if upcoming else '-'}"
                )
        elif action == "run":
            if not key:
                raise CommandError("run 은 작업 key 가 필요하다")
            try:
                run = runner.run_now(key, worker.default_worker_id())
            except LookupError as error:
                raise CommandError(str(error)) from None
            self.stdout.write(f"{run.key} {run.status} {run.output}".rstrip())
        else:
            query = JobRun.objects.filter(parent__isnull=True).order_by("-scheduled_for", "-id")
            if key:
                query = query.filter(key=key)
            limit = int(str(options["limit"]))
            for run in query[:limit]:
                self.stdout.write(
                    f"{run.scheduled_for.isoformat()}\t{run.key}\t{run.status}"
                    f"\t{run.output or run.error}".rstrip()
                )
