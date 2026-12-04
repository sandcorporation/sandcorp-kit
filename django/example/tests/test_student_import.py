"""데모 시나리오 — 수강생 엑셀 일괄 등록(올리기 → 미리보기 → 줄 오류 → 확정).

연락처가 key(upsert), 「수업」은 지금 학원의 수업 이름. 원장은 등록하고, 강사는 올릴 수는 있지만
줄마다 `forbidden`, 열람자는 남의 오류 파일을 받지 못한다.
"""

import io
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import timedelta
from typing import TYPE_CHECKING, Any, cast

import pytest
from booking.followups import SUMMARY_TO
from booking.models import Course, Student
from django.core import mail
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection
from django.test import Client
from openpyxl import Workbook, load_workbook

from sandcorp_kit.audit.models import AuditEvent
from sandcorp_kit.core import events, worker
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.models import Membership, Outbox, Tenant
from sandcorp_kit.perm.models import Role
from sandcorp_kit.sheets import importing
from sandcorp_kit.sheets.models import ImportJob
from sandcorp_kit.sheets.signals import import_committed
from tests import event_compat
from tests.people import login, member
from tests.shared_rows import shared_fixture

if TYPE_CHECKING:
    from django.test.client import _MonkeyPatchedWSGIResponse as Response

HANBIT = {"X-Tenant": "hanbit"}
UPLOAD = "/kit/sheets/specs/students/imports"
HEADERS = ["이름", "연락처", "이메일", "수업"]
Row = list[object]


@dataclass
class World:
    hanbit: Tenant
    director: Client
    teacher: Client
    viewer: Client


@dataclass
class Rows:
    """모듈에서 한 번 만드는 DB 행(`shared_rows.py`) — 로그인한 `Client` 는 시험마다 만든다."""

    hanbit: Tenant
    director: Membership
    teacher: Membership
    viewer: Membership


def _rows() -> Rows:
    hanbit = Tenant.objects.create(slug="hanbit", name="한빛")
    dasom = Tenant.objects.create(slug="dasom", name="다솜")
    director = member(hanbit, "director", "admin")
    # 올리기만 하는 테넌트 역할(수강생 권한 없음) — 줄마다 `forbidden`.
    Role.objects.create(
        tenant=hanbit, key="uploader", name="업로더", scopes=["booking.read", "sheets.import"]
    )
    teacher = member(hanbit, "teacher", "uploader")
    viewer = member(hanbit, "viewer", "viewer")
    with with_tenant(hanbit):
        math = Course.objects.create(name="수학 1반")
        Course.objects.create(name="영어 1반")
        Student.objects.create(name="가상 학생 1", phone="010-0000-0001", course=math)
    with with_tenant(dasom):
        Course.objects.create(name="다른 학원 수업")
    return Rows(hanbit, director, teacher, viewer)


def _clients(rows: Rows) -> World:
    return World(rows.hanbit, login(rows.director), login(rows.teacher), login(rows.viewer))


def _world() -> World:
    return _clients(_rows())


@contextmanager
def _enter_world(rows: Rows) -> Iterator[World]:
    yield _clients(rows)


world = shared_fixture(_rows, _enter_world, name="world")


def _xlsx(rows: list[Row], headers: list[str] = HEADERS) -> bytes:
    book = Workbook()
    sheet = book.active
    assert sheet is not None
    sheet.append(headers)
    for row in rows:
        sheet.append(row)
    out = io.BytesIO()
    book.save(out)
    return out.getvalue()


def _upload(client: Client, content: bytes, name: str = "students.xlsx") -> "Response":
    response: Response = client.post(
        UPLOAD, {"file": SimpleUploadedFile(name, content)}, headers=HANBIT
    )
    return response


def _commit(client: Client, job_id: str, mode: str = "all_or_nothing") -> "Response":
    response: Response = client.post(
        f"/kit/sheets/imports/{job_id}/commit",
        {"mode": mode},
        content_type="application/json",
        headers=HANBIT,
    )
    return response


def _students(world: World) -> dict[str, tuple[str, str, str | None]]:
    with with_tenant(world.hanbit):
        return {
            s.phone: (s.name, s.email, s.course.name if s.course else None)
            for s in Student.objects.select_related("course")
        }


def _coords(body: dict[str, object]) -> set[tuple[object, object, object]]:
    errors = body["errors"]
    assert isinstance(errors, list)
    return {(e["row"], e["column"], e["code"]) for e in errors}


MIXED: list[Row] = [
    ["가상 학생 1 새이름", "010-0000-0001", None, "수학 1반"],
    ["가상 학생 2", "01000000002", "student2@example.com", "영어 1반"],
    ["가상 학생 3", "010-0000-0003", None, "다른 학원 수업"],
    [None, "010-0000-0004", None, None],
]


def test_preview_then_valid_only_commit(world: World) -> None:
    before = _students(world)
    content = _xlsx(MIXED)
    preview = _upload(world.director, content)
    assert preview.status_code == 201, preview.content
    body = preview.json()
    assert (body["status"], body["total"], body["valid"], body["invalid"]) == (
        "validated",
        4,
        2,
        2,
    )
    assert _coords(body) == {(4, "수업", "not_found"), (5, "이름", "required")}

    refused = _commit(world.director, body["id"])
    assert (refused.status_code, refused.json()["error"]) == (400, "import_invalid")
    assert _students(world) == before

    seen: list[ImportJob] = []

    def on_commit(sender: object, job: ImportJob, **_: object) -> None:
        seen.append(job)

    import_committed.connect(on_commit)
    try:
        done = _commit(world.director, body["id"], "valid_only")
    finally:
        import_committed.disconnect(on_commit)
    assert done.status_code == 200, done.content
    assert (done.json()["status"], done.json()["valid"]) == ("committed", 2)
    assert [j.pk for j in seen] == [body["id"]]
    assert _students(world) == {
        "010-0000-0001": ("가상 학생 1 새이름", "", "수학 1반"),
        "010-0000-0002": ("가상 학생 2", "student2@example.com", "영어 1반"),
    }
    events = AuditEvent.objects.filter(
        action__in=["student.created", "student.updated"], via="import"
    )
    assert {(e.action, e.via, e.meta["import_job"]) for e in events} == {
        ("student.created", "import", body["id"]),
        ("student.updated", "import", body["id"]),
    }

    again = _commit(world.director, body["id"], "valid_only")
    assert (again.status_code, again.json()["error"]) == (409, "import_state")
    same_file = _upload(world.director, content).json()
    twice = _commit(world.director, same_file["id"], "valid_only")
    assert (twice.status_code, twice.json()["error"]) == (409, "already_imported")


def test_phone_column_takes_one_number_and_rejects_the_rest(world: World) -> None:
    """연락처 칸(M0.2 ⑥·C7) — 앞 0 빠진 수 칸·`+82` 는 받고, 여러 번호·010 10자리·NBSP 는 거부."""
    rows: list[Row] = [
        ["가상 학생 21", 1000000021],
        ["가상 학생 22", "+82 10-0000-0022"],
        ["가상 학생 23", "010-0000-0023, 010-0000-0024"],
        ["가상 학생 25", "010-0000-0025 010-0000-0026"],
        ["가상 학생 27", "010-000-0027"],
        ["가상 학생 28", "010\u00a00000\u00a00028"],
    ]
    preview = _upload(world.director, _xlsx(rows))
    assert preview.status_code == 201, preview.content
    body = preview.json()
    assert (body["valid"], body["invalid"]) == (2, 4)
    assert _coords(body) == {(r, "연락처", "invalid_phone") for r in (4, 5, 6, 7)}

    done = _commit(world.director, body["id"], "valid_only")
    assert done.status_code == 200, done.content
    phones = set(_students(world))
    assert {"010-0000-0021", "010-0000-0022"} <= phones
    assert not any("0023" in p or "0027" in p for p in phones)


def test_all_or_nothing_saves_everything(world: World) -> None:
    rows: list[Row] = [
        ["가상 학생 5", "010-0000-0005", None, None],
        ["가상 학생 6", "010-0000-0006"],
    ]
    job = _upload(world.director, _xlsx(rows)).json()
    assert _commit(world.director, job["id"]).status_code == 200
    assert {"010-0000-0005", "010-0000-0006"} <= _students(world).keys()


def test_reference_deleted_after_preview_fails_revalidation(world: World) -> None:
    job = _upload(world.director, _xlsx([["가상 학생 7", "010-0000-0007", None, "영어 1반"]]))
    body = job.json()
    assert body["valid"] == 1
    with with_tenant(world.hanbit):
        Course.objects.filter(name="영어 1반").delete()
    refused = _commit(world.director, body["id"])
    assert (refused.status_code, refused.json()["error"]) == (409, "revalidation_failed")
    assert "010-0000-0007" not in _students(world)
    after = world.director.get(f"/kit/sheets/imports/{body['id']}", headers=HANBIT).json()
    assert (after["status"], after["valid"], after["invalid"]) == ("validated", 0, 1)
    assert _coords(after) == {(2, "수업", "not_found")}


def test_revalidation_failure_returns_to_validated_and_commits_again(world: World) -> None:
    """전이표 `revert` 뒤 다시 `commit` — 재검증 실패는 끝 상태가 아니다(M0.2 ② ImportJob)."""
    job = _upload(world.director, _xlsx([["가상 학생 8", "010-0000-0008", None, "영어 1반"]]))
    job_id = job.json()["id"]
    with with_tenant(world.hanbit):
        Course.objects.filter(name="영어 1반").delete()
    assert _commit(world.director, job_id).status_code == 409
    with with_tenant(world.hanbit):
        Course.objects.create(name="영어 1반")
    done = _commit(world.director, job_id)
    assert (done.status_code, done.json()["status"]) == (200, "committed")
    assert _students(world)["010-0000-0008"] == ("가상 학생 8", "", "영어 1반")
    again = _commit(world.director, job_id)
    assert (again.status_code, again.json()["error"]) == (409, "import_state")


def test_exported_file_imports_with_no_change(world: World) -> None:
    with with_tenant(world.hanbit):
        Student.objects.create(name="가상 학생 8", phone="010-0000-0008", email="s8@example.com")
    exported = world.director.get(
        "/api/students/export", {"reveal": "1", "reason": "백업"}, headers=HANBIT
    )
    assert exported.status_code == 200
    content = b"".join(exported.streaming_content)  # type: ignore[attr-defined]
    before = _students(world)
    changes = AuditEvent.objects.filter(kind=AuditEvent.Kind.CHANGE).count()
    job = _upload(world.director, content).json()
    assert (job["valid"], job["invalid"]) == (2, 0)
    assert _commit(world.director, job["id"]).status_code == 200
    assert _students(world) == before
    assert AuditEvent.objects.filter(kind=AuditEvent.Kind.CHANGE).count() == changes


def test_rows_forbidden_and_error_file_access(world: World) -> None:
    """강사는 올릴 수 있지만 수강생 권한이 없어 줄마다 forbidden. 오류 파일은 올린 사람과
    `sheets.import` 보유자만 — 열람자는 403."""
    job = _upload(world.teacher, _xlsx([["가상 학생 9", "010-0000-0009", None, None]])).json()
    assert _coords(job) == {(2, "연락처", "forbidden")}
    url = f"/kit/sheets/imports/{job['id']}/errors.xlsx"
    own = world.teacher.get(url, headers=HANBIT)
    assert own.status_code == 200
    sheet = load_workbook(io.BytesIO(own.content)).active
    assert sheet is not None
    rows = list(sheet.iter_rows(values_only=True))
    # 올린 사람에게도 지금 읽을 수 없는 열(연락처·이메일 — student.read_contact)은 빠진다
    assert rows[0] == ("이름", "수업", "오류")
    assert rows[1] == ("가*****9", None, "연락처: 권한이 없다")  # 개인정보 칸은 마스킹
    assert world.director.get(url, headers=HANBIT).status_code == 200
    denied = world.viewer.get(url, headers=HANBIT)
    assert (denied.status_code, denied.json()["error"]) == (403, "insufficient_scope")
    assert world.viewer.get(f"/kit/sheets/imports/{job['id']}", headers=HANBIT).status_code == 403


def test_review_teacher_reads_director_upload(world: World) -> None:
    """원장이 올린 파일을 `sheets.import` 만 가진 강사가 읽으면 — 값은 숨기고 오류 파일은 403.

    가져오기 출구(작업 JSON·미리보기·오류 파일)는 내보내기와 같은 필드 공개를 따르고, 올린 사람이
    아니면 대상 쓰기 권한(`write_scope`)이 있어야 줄 값을 본다."""
    job = _upload(
        world.director, _xlsx([["가상 학생 9", "010-0000-0009", "not-mail", "없는 수업"]])
    ).json()
    assert {(e["column"], e["value"]) for e in job["errors"]} == {
        ("이메일", "***"),  # 개인정보 칸의 올린 값은 마스킹해 저장한다
        ("수업", "없는 수업"),
    }
    url = f"/kit/sheets/imports/{job['id']}"
    seen = world.teacher.get(url, headers=HANBIT)
    assert seen.status_code == 200
    assert {(e["column"], e["value"]) for e in seen.json()["errors"]} == {
        ("이메일", ""),
        ("수업", ""),
    }
    denied = world.teacher.get(f"{url}/errors.xlsx", headers=HANBIT)
    assert (denied.status_code, denied.json()["error"]) == (403, "insufficient_scope")
    assert world.director.get(f"{url}/errors.xlsx", headers=HANBIT).status_code == 200


def test_own_upload_hides_columns_the_uploader_cannot_read(world: World) -> None:
    job = _upload(world.teacher, _xlsx([["가상 학생 9", "010-0000-0009", "not-mail", None]]))
    values = {(e["column"], e["value"]) for e in job.json()["errors"]}
    assert ("이메일", "") in values and all(v != "not-mail" for _, v in values)


def test_error_file_keeps_formulas_as_text(world: World) -> None:
    job = _upload(world.director, _xlsx([["=1+1", "nope", None, None]])).json()
    response = world.director.get(f"/kit/sheets/imports/{job['id']}/errors.xlsx", headers=HANBIT)
    sheet = load_workbook(io.BytesIO(response.content)).active
    assert sheet is not None
    cell = sheet["A2"]
    assert (cell.value, cell.data_type) == ("=**1", "s")  # 이름 칸은 마스킹, 그래도 글자 칸


def test_upload_limits_and_bad_files(world: World) -> None:
    big = _upload(world.director, b"\0" * (11 * 1024 * 1024))
    assert (big.status_code, big.json()["error"]) == (413, "file_too_large")
    garbage = _upload(world.director, b"not a zip")
    assert (garbage.status_code, garbage.json()["error"]) == (400, "invalid_file")
    missing = _upload(world.director, _xlsx([["가상 학생"]], headers=["이름"]))
    assert missing.json() == {
        "error": "invalid_file",
        "message": "key 열이 없다",
        "fields": {"연락처": ["required"]},
    }
    assert world.viewer.post(UPLOAD, {}, headers=HANBIT).status_code == 400  # file 없음
    with with_tenant(world.hanbit):
        assert not ImportJob.objects.exists()


def test_viewer_cannot_upload(world: World) -> None:
    denied = _upload(world.viewer, _xlsx([["가상 학생", "010-0000-0010"]]))
    assert (denied.status_code, denied.json()["error"]) == (403, "insufficient_scope")


def test_retention_purges_files(world: World) -> None:
    job = _upload(world.director, _xlsx([["가상 학생 11", "nope"]])).json()
    with with_tenant(world.hanbit):
        ImportJob.objects.filter(pk=job["id"]).update(created_at=now() - timedelta(days=8))
        assert importing.purge_expired() == 1
        assert importing.purge_expired() == 0
        purged = ImportJob.objects.get(pk=job["id"])  # check_tenancy: allow — 시험
    assert (purged.status, bytes(purged.content)) == ("expired", b"")
    url = f"/kit/sheets/imports/{job['id']}/errors.xlsx"
    assert world.director.get(url, headers=HANBIT).status_code == 404
    assert _commit(world.director, job["id"]).json()["error"] == "import_state"


def test_committing_lease(world: World) -> None:
    """확정 중(임대 유효)이면 409, 임대가 끝난 committing 은 다시 집는다."""
    job = _upload(world.director, _xlsx([["가상 학생 12", "010-0000-0012"]])).json()
    with with_tenant(world.hanbit):
        rows = ImportJob.objects.filter(pk=job["id"])
        rows.update(status="committing", locked_until=now() + timedelta(minutes=5))
        assert _commit(world.director, job["id"]).json()["error"] == "import_state"
        rows.update(locked_until=now() - timedelta(seconds=1))
    assert _commit(world.director, job["id"]).json()["status"] == "committed"


def test_other_tenant_cannot_see_job(world: World) -> None:
    job = _upload(world.director, _xlsx([["가상 학생 13", "010-0000-0013"]])).json()
    dasom = Tenant.objects.get(slug="dasom")
    outsider = login(member(dasom, "dasom-director", "admin"))
    response = outsider.get(f"/kit/sheets/imports/{job['id']}", headers={"X-Tenant": "dasom"})
    assert response.status_code == 404


# --- 실제 DB 경합(PostgreSQL·MySQL) ---


def _race(count: int, body: object) -> list[int]:
    barrier = threading.Barrier(count)
    codes: list[int] = []
    errors: list[BaseException] = []
    lock = threading.Lock()

    def run() -> None:
        try:
            barrier.wait(5)
            code = body()  # type: ignore[operator]
            with lock:
                codes.append(code)
        except BaseException as error:  # 스레드 오류를 본 스레드로 넘긴다
            errors.append(error)
        finally:
            connection.close()

    threads = [threading.Thread(target=run) for _ in range(count)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(10)
    assert not errors, errors
    return sorted(codes)


@pytest.fixture
def live_world(transactional_db: None) -> Iterator[World]:
    if connection.vendor == "sqlite":
        pytest.skip("SQLite 대체 금지 — PostgreSQL·MySQL 칸에서 돈다")
    yield _world()


def test_same_job_committed_twice_at_once(live_world: World) -> None:
    world = live_world
    job = _upload(world.director, _xlsx([["가상 학생 14", "010-0000-0014"]])).json()
    codes = _race(2, lambda: _commit(world.director, job["id"]).status_code)
    assert codes == [200, 409]
    with with_tenant(world.hanbit):
        assert Student.objects.filter(phone="010-0000-0014").count() == 1


def test_two_jobs_create_same_key_at_once(live_world: World) -> None:
    """다른 파일 둘이 같은 새 연락처를 동시에 만든다 → 유일 제약으로 한쪽만."""
    world = live_world
    first = _upload(world.director, _xlsx([["가상 학생 A", "010-0000-0015"]])).json()
    second = _upload(world.director, _xlsx([["가상 학생 B", "010-0000-0015"]])).json()
    ids = iter([first["id"], second["id"]])
    lock = threading.Lock()

    def commit() -> int:
        with lock:
            job_id = next(ids)
        return _commit(world.director, job_id).status_code

    codes = _race(2, commit)
    # PostgreSQL: 뒤 쪽 INSERT 가 유일 제약에 걸려 `exists` → 409. MySQL(REPEATABLE READ):
    # 뒤 쪽의 잠금 읽기가 앞 쪽이 커밋한 행을 보고 upsert 갱신 → 200. 어느 쪽이든 행은 하나.
    assert codes in ([200, 409], [200, 200])
    with with_tenant(world.hanbit):
        assert Student.objects.filter(phone="010-0000-0015").count() == 1
        assert ImportJob.objects.filter(status="committed").count() == codes.count(200)


def test_compat_vector_import_committed(world: World) -> None:
    """호환 벡터 `core/events/sheets.import.committed.json`."""
    row: Row = ["가상 학생 1 새이름", "010-0000-0001", None, "수학 1반"]
    job_id = _upload(world.director, _xlsx([row])).json()["id"]
    with event_compat.recording("sheets.import.committed") as seen:
        _commit(world.director, job_id, "valid_only")
    event_compat.check("valid_only", seen, "sheets.import.committed")


def test_committed_import_reaches_summary_mail_through_subscriber(world: World) -> None:
    """데모 시나리오(M0.2 ⑤) — 명단 확정(HTTP) → `sheets.import.committed` 봉투 → 구독 배달이
    후속 행만 → 후속 처리기가 배달 밖에서 요약 메일 한 통. 다시 돌려도 메일은 그대로 한 통."""
    row: Row = ["가상 학생 1 새이름", "010-0000-0001", None, "수학 1반"]
    job_id = _upload(world.director, _xlsx([row])).json()["id"]
    assert _commit(world.director, job_id).status_code == 200
    [event] = Outbox.objects.filter(topic=events.TOPIC)
    envelope = events.EventEnvelope.from_json(cast(Any, event.payload)["envelope"])
    assert (envelope.name, envelope.payload) == ("sheets.import.committed", {"job": job_id})
    assert envelope.tenant_id == str(world.hanbit.pk)
    assert envelope.actor is not None and envelope.actor["via"] == "import"
    worker.run_once("w1")  # 구독 배달 — 메일은 아직
    assert mail.outbox == []
    worker.run_once("w1")  # 후속 처리기
    worker.run_once("w1")
    assert [m.to for m in mail.outbox] == [[SUMMARY_TO]]
    assert job_id in mail.outbox[0].body
    worker.run_once("w1")  # 다시 돌려도 그대로 한 통
    assert len(mail.outbox) == 1
    assert set(Outbox.objects.values_list("status", flat=True)) == {"done"}
