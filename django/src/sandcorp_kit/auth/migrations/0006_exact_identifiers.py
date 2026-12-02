"""외부 식별자 열 여섯 개를 글자 그대로 비교하는 열로 바꾼다(MySQL·MariaDB 만).

모델 상태는 `AlterField` 여섯 개와 같다. DB 쪽은 모델마다 `ALTER TABLE … MODIFY` 한 문장으로 묶었다 —
`AlterField` 를 열마다 돌리면 MySQL 이 `FederatedSubject`·`FederatedClient` 표를 두 번 다시 만든다
(`MODIFY` 는 ALGORITHM=COPY 라 복사 동안 그 표 쓰기가 막힌다). PostgreSQL·SQLite 는 열 정의가 그대로라 하지 않는다.

MySQL DDL 은 트랜잭션이 아니다 — 중간에 실패하면 표 단위로 반쯤 적용돼 있고 다시 적용하면 같은 결과다(멱등).
MySQL 8.0.17 미만은 NO PAD 이진 collation 이 없어 첫 `MODIFY` 전에 `NotSupportedError` 로 멈춘다.
"""

from django.db import migrations, models
from django.db.backends.base.schema import BaseDatabaseSchemaEditor
from django.db.migrations.state import StateApps

import sandcorp_kit.core.dbfields

# 모델 → (열, 최대 길이)
EXACT_COLUMNS: dict[str, list[tuple[str, int]]] = {
    "externalidentity": [("provider_sub", 255)],
    "federatedclient": [("iss", 255), ("client_id", 255)],
    "federatedsubject": [("iss", 255), ("sub", 255)],
    "oauthclient": [("client_id", 512)],
}


def _modify(apps: StateApps, schema_editor: BaseDatabaseSchemaEditor, exact: bool) -> None:
    connection = schema_editor.connection
    if connection.vendor != "mysql":
        return
    quote = schema_editor.quote_name
    for model_name, columns in EXACT_COLUMNS.items():
        clauses = []
        for column, length in columns:
            field: models.CharField[str, str] = (
                sandcorp_kit.core.dbfields.ExactCharField(max_length=length)
                if exact
                else models.CharField(max_length=length)
            )
            params = field.db_parameters(connection)  # 지원하지 않는 서버면 여기서 멈춘다
            clause = f"MODIFY {quote(column)} {params['type']} NOT NULL"
            if params.get("collation"):
                clause += f" COLLATE {quote(str(params['collation']))}"
            clauses.append(clause)
        table = apps.get_model("kit_auth", model_name)._meta.db_table
        schema_editor.execute(f"ALTER TABLE {quote(table)} {', '.join(clauses)}")


def exact(apps: StateApps, schema_editor: BaseDatabaseSchemaEditor) -> None:
    _modify(apps, schema_editor, True)


def default(apps: StateApps, schema_editor: BaseDatabaseSchemaEditor) -> None:
    _modify(apps, schema_editor, False)


class Migration(migrations.Migration):
    dependencies = [
        ("kit_auth", "0005_client_id_constraint"),
    ]

    operations = [
        migrations.SeparateDatabaseAndState(
            state_operations=[
                migrations.AlterField(
                    model_name="externalidentity",
                    name="provider_sub",
                    field=sandcorp_kit.core.dbfields.ExactCharField(max_length=255),
                ),
                migrations.AlterField(
                    model_name="federatedclient",
                    name="client_id",
                    field=sandcorp_kit.core.dbfields.ExactCharField(max_length=255),
                ),
                migrations.AlterField(
                    model_name="federatedclient",
                    name="iss",
                    field=sandcorp_kit.core.dbfields.ExactCharField(max_length=255),
                ),
                migrations.AlterField(
                    model_name="federatedsubject",
                    name="iss",
                    field=sandcorp_kit.core.dbfields.ExactCharField(max_length=255),
                ),
                migrations.AlterField(
                    model_name="federatedsubject",
                    name="sub",
                    field=sandcorp_kit.core.dbfields.ExactCharField(max_length=255),
                ),
                migrations.AlterField(
                    model_name="oauthclient",
                    name="client_id",
                    field=sandcorp_kit.core.dbfields.ExactCharField(max_length=512),
                ),
            ],
            database_operations=[migrations.RunPython(exact, default)],
        ),
    ]
