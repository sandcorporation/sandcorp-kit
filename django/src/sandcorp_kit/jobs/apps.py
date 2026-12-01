from django.apps import AppConfig


class JobsConfig(AppConfig):
    name = "sandcorp_kit.jobs"
    label = "kit_jobs"
    default_auto_field = "django.db.models.BigAutoField"

    def ready(self) -> None:
        from django.utils.module_loading import autodiscover_modules

        from sandcorp_kit.core import outbox, worker
        from sandcorp_kit.jobs import calls, registry, runner  # noqa: F401 — registry: 등록부

        outbox.register(calls.TOPIC, calls.CallHandler())
        worker.add_step(runner.step)
        autodiscover_modules("jobs")  # 앱마다 `jobs.py` 의 `@periodic`·`@task` 를 등록한다
