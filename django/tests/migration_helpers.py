"""마이그레이션 되돌림 시험의 도우미 — 되돌린 마이그레이션을 비싸지 않게 다시 앞으로 보낸다."""

from __future__ import annotations

from collections.abc import Collection

from django.core.management import call_command
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.db.migrations.migration import Migration
from django.db.migrations.state import ProjectState

Plan = list[tuple[Migration, bool]]  # (마이그레이션, 표만 고치지 않고 기록만 바꿨나)


def rollback(
    executor: MigrationExecutor,
    targets: list[tuple[str, str | None]],
    done: Plan | None = None,
    real_apps: Collection[str] | None = None,
) -> Plan:
    """`targets` 까지 되돌린다. `done` 을 주면 되돌린 것을 거기에 바로 쌓는다(중간에 못 되돌려
    멈춰도 `restore` 할 수 있다).

    Django 는 되돌릴 마이그레이션에 기대는 다른 앱의 마이그레이션도 먼저 되돌리게 한다. 그것들은
    시험이 보려는 것이 아니고, 표를 실제로 되돌리려면 마이그레이션마다 모델 상태를 그려(렌더) CPU 가
    든다 — 15개면 1.7초(CI). 그래서 실제로 되돌리는 것은 `real_apps`(기본: `targets` 의 앱)의
    것뿐이고, 나머지는 적용 기록만 바꾼다(표는 그대로 — `restore` 가 기록만 되돌린다). 다른 앱의
    표가 되돌릴 표를 가리키면(외래키) 실제 되돌림이 막히니 그 앱을 `real_apps` 에 넣는다.

    `executor.migrate` 는 프로젝트 전체 마이그레이션의 상태를 모델로 다 그려 CPU 가 1초 넘게 든다
    (`sqlmigrate --backwards` 와 같은 방식으로 줄인다): 마이그레이션마다 그 조상만으로 만든 직전
    상태에서 되돌린다."""
    real = {label for label, _ in targets} if real_apps is None else set(real_apps)
    raw = executor.migration_plan(targets)
    assert all(backwards for _, backwards in raw)
    plan = [(m, m.app_label not in real) for m, _ in raw]
    for migration, fake in plan:
        before = (
            ProjectState()
            if fake
            else executor.loader.project_state((migration.app_label, migration.name), at_end=False)
        )
        executor.unapply_migration(before, migration, fake=fake)
        if done is not None:
            done.append((migration, fake))
    return plan


def restore(plan: Plan) -> None:
    """`rollback` 이 되돌린 것을 원래 끝점으로 되돌린다(기록만 바꾼 것은 기록만).

    `migrate` 의 사전 점검(`databases` 와 함께 도는 검사)은 `check` 로 그대로 돌린다. 마이그레이션은
    되돌릴 때처럼 각자의 조상만으로 만든 직전 상태에서 적용한다 — `migrate` 는 전체 상태를
    마이그레이션마다 다시 그려 CPU 가 1초를 넘었다."""
    try:
        call_command("check", databases=["default"])
    finally:
        executor = MigrationExecutor(connection)
        for migration, fake in reversed(plan):
            before = (
                ProjectState()
                if fake
                else executor.loader.project_state(
                    (migration.app_label, migration.name), at_end=False
                )
            )
            executor.apply_migration(before, migration, fake=fake)
