# sheets — 엑셀 내보내기·가져오기 (M7, `kit_sheets`)

열 정의(`SheetSpec`) 하나로 내보내기·양식, 그리고 가져오기(K17)를 한다. 설치: extras `sheets`(openpyxl).

## SheetSpec

```python
BOOKING_SHEET = SheetSpec("bookings", BOOKINGS, title="예약", columns=[
    Column("번호", "id", "int"),
    Column("상태", "status", "choice", choices={"requested": "신청", ...}, example="신청"),
    Column("연락처", "student__phone", "phone"),
])
```

| 자리 | 뜻 |
|---|---|
| `key` | 시트 이름(파일 이름 `<key>.xlsx`) |
| `list_spec` | 목록 정의(core 「목록」). 필터·검색·정렬·필드 공개를 그대로 쓴다 |
| `columns` | 1~`max_columns`(기본 100)개. 제목은 겹치지 않는다 |
| `title` | 시트 탭 이름(없으면 `key`, 31자까지) |

`Column(header, field, type="text", required=False, choices={}, example="", format=None)`

- `field` 는 `list_spec.fields` 안의 경로여야 한다(아니면 설정 오류).
- `type`: `text`·`int`·`decimal`·`date`·`datetime`·`bool`·`choice`·`phone`·`email`·`money`.
- `choices`(저장값 → 표시값)는 `choice` 열에만, `choice` 열에는 반드시.
- `format`: 저장값 → 칸 값(기본 규칙 대신).
- `parse`: 가져오기에서 타입 규칙으로 읽은 값 → 저장값(참조 찾기 등). 못 찾으면 `CellError("not_found")`.

가져오기 자리(`SheetSpec`):

| 자리 | 뜻 |
|---|---|
| `save_row` | **필수**(가져오기). 업무 서비스 함수 `(주체, 값, 기존 행 또는 None)`. 값은 파일에 있는 열만(열 `field` → 저장값). 모델을 직접 저장하는 기본값은 없다 |
| `key_fields` | 갱신·중복 기준 필드(열의 모델 필드, 경로 아님). key 칸은 필수 |
| `mode` | `create`(기본 — 있으면 `exists`)·`upsert`(있으면 기존 행을 `save_row` 에 넘김). upsert 는 모델에 조건 없는 `UniqueConstraint(tenant, *key_fields)` 가 있어야 등록된다 |
| `write_scope` | 미리보기에서 줄마다 `check(주체, write_scope, 기존 행)` — 거부면 `forbidden` |
| `max_rows`·`max_columns` | 5만·100(시트별 덮어쓰기) |

등록: 앱의 `sheets.py` 에서 `register(SheetSpec(...))` — `kit_sheets` 가 `ready()` 에서 읽는다.

## 내보내기

`export_response(spec, request, principal, queryset=None)` — 데모 `GET /api/bookings/export`.

| 쿼리 | 뜻 |
|---|---|
| `q`·`filter[…]`·`sort` | 목록 규약 그대로. 정렬이 없으면 목록의 기본 정렬, 끝에 `pk` |
| `page`·`group_by` | 쓰지 않는다 → 400 `invalid_filter` |
| `format` | `xlsx`(기본)·`csv`. 그 밖 → 400 `invalid_filter` |
| `encoding` | CSV 만. `utf-8`(기본, BOM 붙임)·`cp949`. CP949 로 못 쓰는 글자는 `?` |

- 열은 필드 공개로 거른다 — 읽을 수 없는 필드(경로의 어느 마디라도)의 열은 빠진다. 못 읽는 필드로 거르면 400.
- 첫 줄 제목. xlsx 는 write-only 로 써서 임시 파일(8MB 넘으면 디스크)로 흘리고, CSV 는 줄 단위 스트리밍.
- 10만 줄(`EXPORT_MAX_ROWS`) 넘으면 501 `feature_unavailable`(`module: storage`) — jobs 작업 + storage 서명 주소는 storage 모듈 뒤.
- privacy 모듈(`kit_privacy`)이 설치돼 있고 보이는 열에 `pii` 표시 필드가 있으면 마스킹이 기본이다. 쿼리 `reason`(사유, 필수 — `PRIVACY.REQUIRE_REASON`)·`reveal=1`(원문, `privacy.reveal` 스코프 + 사유 필요)을 목록 인자로 보기 전에 뗀다. 사유 없음 → 400 `invalid_args`, 스코프 없는 `reveal` → 403 `insufficient_scope`(둘 다 아무 것도 나가기 전). 나간 만큼 접속기록 `export`(건수·사유·필드). 규약은 spec/modules/privacy.md 「내보내기·다운로드·가져오기」.

### 칸 규칙

| 타입 | xlsx 칸 | CSV |
|---|---|---|
| `text`·`email` | 문자열 칸 | 글자(수식 방지) |
| `int` | 수 | 수 |
| `decimal`·`money` | 수, 서식 `0.##########`·`#,##0` | 수 |
| `date` | 날짜, `yyyy-mm-dd` | `2026-03-05` |
| `datetime` | 현재 시간대의 벽시계(시간대 없음, 초 버림), `yyyy-mm-dd hh:mm` | `2026-03-05 18:00` |
| `bool` | `예`·`아니오` | 같음 |
| `choice` | 표시값(모르는 값은 저장값) | 같음 |
| `phone` | 읽히는 번호(바깥 문법·저장 표현 `+8210…`·`tel:`)는 `formatted()`(`010-0000-1234`·`02-1234-5678`·`1588-1234`), 옛 값(파싱 안 됨)은 원문 그대로 | 같음 |

빈 값(`None`·`""`)은 빈 칸. xlsx 에 쓸 수 없는 제어 글자는 지운다.

### 수식 방지

- xlsx: 글자 칸은 언제나 문자열 칸(`data_type='s'`) — `=1+1` 도 수식이 되지 않는다.
- CSV: `=`·`+`·`-`·`@`·탭·CR 로 시작하는 글자 값(제목 포함) 앞에 `'`. 수 열의 음수는 수로 쓰므로 붙이지 않는다.

벡터: `spec/vectors/sheets/export-cells.json`.

## 양식

`template_response(spec)` — 데모 `GET /api/bookings/template.xlsx`. 제목 줄 + 예시 줄(`example`) + `choice`·`bool` 열의 드롭다운(데이터 유효성, 2행~끝). 모든 열을 담는다(필드 공개와 무관 — 값이 없다).

## 가져오기

HTTP(`path("kit/sheets/", include(import_urls(<요청 → 주체>)))`, 데모 `/kit/sheets/`):

| 길 | 뜻 |
|---|---|
| `POST specs/<key>/imports` | 올리기(multipart `file`) → 201 작업(미리보기 끝, `validated`) |
| `GET imports/<id>` | 작업 |
| `POST imports/<id>/commit` | 확정 `{"mode": "all_or_nothing"(기본)·"valid_only"}` → 200 작업(`committed`) |
| `GET imports/<id>/errors.xlsx` | 오류 파일 |

- 올리기·확정은 `sheets.import` 스코프. 작업은 **올린 사람** 또는 `sheets.import` 보유자만(그 밖 403 `insufficient_scope`, 보안 기록). 다른 테넌트의 작업은 404.
- 가져오기 출구(작업 본문 = 미리보기 `errors[]`, 오류 파일)는 내보내기와 같은 필드 공개(`visible_columns`)를 따른다 — 보는 사람이 읽을 수 없는 열의 `errors[].value` 는 `""`, 오류 파일에서는 그 열을 뺀다.
- 올린 사람이 아니면 대상 쓰기 권한(`write_scope`, 없으면 `sheets.import` 만)도 있어야 줄 값을 본다 — 없으면 `errors[].value` 는 모두 `""`, 오류 파일은 403 `insufficient_scope`(보안 기록). 원본 내려받기 길은 없다.
- 작업 본문: `id`·`spec`·`file_name`·`status`·`total`·`valid`·`invalid`·`errors[]`·`commit_mode`·`created_at`·`committed_at`.

### 자원 제한

파싱 전에 거부하고 작업을 만들지 않는다.

| 한도 | 거부 |
|---|---|
| 파일 10MB | 413 `file_too_large`(받은 크기로 — 읽기 전) |
| 압축 해제 합계 100MB·항목 1만(zip 폭탄) | 413 `file_too_large`(zip 목차로 — 풀기 전) |
| 시트 1개, xlsx 아님 | 400 `invalid_file` |
| 행 5만(제목 줄 빼고)·열 100 | 413 `too_many_rows`(선언 크기로 먼저, 선언이 없거나 거짓이면 세다가 끊는다) |
| 필수·key 열 제목이 없다, 제목이 겹친다 | 400 `invalid_file`(`fields` 에 `{제목: ["required"]}`) |

파싱은 openpyxl `read_only=True`. 모르는 제목의 열(오류 파일의 「오류」 등)은 무시하고, 파일에 없는 선택 열은 값에 담지 않는다(그 필드는 바꾸지 않는다). 값이 하나도 없는 줄은 세지 않는다.

### 칸 읽기

내보내기 칸 규칙의 역 — 내보낸 파일을 그대로 가져오면 변경 0. 앞뒤 공백은 지운다. 빈 칸은 None(필수면 `required`).

| 타입 | 받는 값 | 틀리면 |
|---|---|---|
| `text`·`email` | 글자(수 칸 `12.0` → `12`). `email` 은 메일 주소 검사 | `invalid_type` |
| `int` | 수, `1,000` | `invalid_type`(소수 포함) |
| `decimal`·`money` | 수, `1,234.5`, `money` 는 `1,000원`·`₩1,000` | `invalid_type` |
| `date` | 날짜 칸, 엑셀 일련번호(`46086` → 2026-03-05), `2026-03-05`·`2026.03.05`·`2026/03/05` | `invalid_type` |
| `datetime` | 일시 칸(벽시계 → 현재 시간대), 일련번호, `2026-03-05 18:00`(초 있어도 됨) | `invalid_type` |
| `bool` | `예`·`아니오`(그리고 `Y`·`N`·`O`·`X`·`true`·`false`·`1`·`0`), 논리 칸 | `invalid_choice` |
| `choice` | 표시값 또는 저장값 | `invalid_choice` |
| `phone` | `core.phone.parse`(spec/modules/core.md 「전화번호」) → `formatted()`(`01000001234` → `010-0000-1234`, `+1 202 555 0123` → `+1 2025550123`). 정수 칸 9–10자리이고 앞이 `1`·`2`–`6`·`70` 이면 빠진 앞 0 을 붙인다(`1000001234`). 여러 번호·010 10자리·Unicode 구분자·전각 숫자는 거부 | `invalid_phone` |

- **수식 칸은 계산하지 않고 `invalid_type`**. 문자열 칸의 `=1+1`·`@SUM(A1)` 은 그대로 글자다.
- 다음 열의 `parse` 훅이 저장값을 만든다(참조 → `not_found`).

벡터: `spec/vectors/sheets/import-cells.json`.

### 줄 오류

줄마다 `{row, column, code, message, value}` — `row` 는 엑셀 표시 행(제목 줄 = 1), `column` 은 제목 글자, `value` 는 칸 글자(200자까지).

| 코드 | 언제 | 열 |
|---|---|---|
| `required` | 필수·key 칸이 비었다 | 그 칸 |
| `invalid_type`·`invalid_choice` | 칸 읽기 실패 | 그 칸 |
| `not_found` | 참조 대상이 없다(다른 테넌트 것 포함) — `parse` 훅 | 그 칸 |
| `duplicate_in_file` | 같은 key 가 파일 앞 줄에 있다(뒤 줄에) | 첫 key 열 |
| `exists` | `create` 모드에서 이미 있다, 또는 확정 중 동시 가져오기가 먼저 만들었다(유일 제약) | 첫 key 열(없으면 첫 열) |
| `forbidden` | `write_scope` 객체 판단 거부, 또는 `save_row` 가 `insufficient_scope` | 첫 key 열(없으면 첫 열) |
| `masked_value` | privacy 설치 시, `pii` 열의 값에 `*` 가 있다 — 마스킹한 내보내기를 그대로 되올려 원문을 덮는 것을 막는다 | 그 칸 |

`pii` 열의 줄 오류 `value` 는 저장 전에 마스킹한다(작업 JSON·오류 파일에 원문이 없다). 오류 파일 내려받기는 접속기록 `download`, 확정은 `import` 로 남는다.

칸 오류가 있는 줄은 DB 검사(`exists`·`forbidden`)를 하지 않는다. 벡터: `spec/vectors/sheets/import-files.json`(+ `import/*.xlsx`, 생성기 `tools/make_sheet_vectors.py`).

### ImportJob

`id`(ULID), `tenant`, `spec_key`, `file_name`, `file_hash`(sha256), `content`(원본 바이트 — storage 모듈 전까지 DB), `status`, `commit_mode`, `total`·`valid`·`invalid`, `errors[]`, `created_by`(내부 사용자 id, 없으면 `iss sub`), `created_at`, `locked_until`(확정 임대), `claims`(확정 주인 표지 — 잡을 때마다 1 올림), `committed_at`, `committed_hash`, `purged_at`, `error`.

#### 상태 전이

| 지금 | 다음 | 언제 |
|---|---|---|
| (없음) | `validated` | 올리기 — 미리보기까지 한 번에(`uploaded` 는 비동기 검증용 자리) |
| `uploaded`·`validated` | `committing` | 확정 시작(행 `FOR UPDATE`, 임대 10분 커밋) |
| `committing`(임대 끝) | `committing` | 다른 확정이 다시 집는다(앞 확정은 죽었다) |
| `committing` | `committed` | 줄 저장 끝(같은 트랜잭션) |
| `committing` | `validated` | 재검증 거부(`revalidation_failed`·`import_invalid`)·`already_imported` — 수와 오류를 새 결과로 |
| `committing` | `failed` | 예기치 않은 오류(`error` 에 남김, 줄 저장은 롤백) |
| `uploaded`·`validated` | `expired` | 보관 기간이 지났다 |
| `committing`(임대 끝) | `expired` | 보관 기간이 지났고 임대도 끝났다(확정이 죽은 채 남은 행) — 원본을 지운다 |

`committing`(임대 유효)·`committed`·`failed`·`expired` 를 확정하면 409 `import_state`.

전이표 `sheets.importing.IMPORT`(spec/modules/core.md 「상태 전이표」, 벡터 [`vectors/sheets/transitions.json`](../vectors/sheets/transitions.json)):

| 간선 | 출발 → 도착 | 쓰는 자리 |
|---|---|---|
| 생성 | `validated` 만(`check_initial`) | `upload` |
| `commit` | `uploaded`·`validated`·`committing`(`locked_until` 이 NULL 이거나 `<= NOW`) → `committing` | `_claim` — 행 잠금 아래, guard 는 읽은 상태. `locked_until` 과 주인 표지 `claims`(1 올림)를 함께 쓴다 |
| `finish` | `committing` → `committed` | 확정 끝 — 줄 저장과 같은 트랜잭션, guard 는 주인 조건 |
| `revert`·`fail` | `committing` → `validated`·`failed` | `_release` — guard 는 주인 조건 |
| `expire` | `uploaded`·`validated`·`committing`(`locked_until` 이 NULL 이거나 `<= NOW`) → `expired` | `purge_expired` — guard 는 읽은 상태·`claims`(그사이 확정이 잡았으면 0행, 건너뜀). 끝 상태 행은 상태를 쓰지 않고 내용만 지운다. 임대가 살아 있는 `committing` 은 건너뛴다 |

주인 조건은 잡을 때의 `claims` AND `locked_until > NOW`(다시 잡기 `<= NOW` 의 여집합)이다. 확정이 임대(10분)를 넘기거나 그사이 다른 확정이 다시 잡았으면 끝 쓰기가 0행이라 줄 저장까지 롤백하고, 되돌림·실패 쓰기도 하지 않는다 — 409 `import_state`. 만료된 `committing` 행은 다음 확정이 다시 잡는다(E3 #82, 벡터 [`vectors/core/compat/transitions/importjob.json`](../vectors/core/compat/transitions/importjob.json) `late_commit`·`e3_*`·`purge_race`).

### 확정

1. `sheets.import` 확인 → 작업 행을 `FOR UPDATE` 로 잠가 `committing` 으로 바꾸고 커밋(같은 작업 동시 확정은 한쪽만 — 다른 쪽 409 `import_state`).
2. 한 트랜잭션 안에서 원본을 **처음부터 다시 읽고 검증**한다(미리보기 뒤 바뀐 데이터·권한·참조 반영). upsert 기존 행은 `select_for_update`.
3. `all_or_nothing`: 오류 줄이 하나라도 있으면 0줄 — 결과가 미리보기와 다르면 409 `revalidation_failed`, 같으면 400 `import_invalid`. `valid_only`: 오류 줄을 빼고 저장.
4. 줄마다 savepoint 안에서 `save_row(주체 via=import, 값, 기존 행)`. `CellError`·`insufficient_scope`(→ `forbidden`)·`not_found`·유일 제약 위반(→ `exists`)은 그 줄의 오류(all_or_nothing 이면 전체 롤백, `revalidation_failed`).
5. 줄 저장의 감사 기록은 `via=import`, `meta.import_job=<작업 id>`(감사 문맥 `meta`).
6. `committed` 로 바꾸며 `committed_hash = file_hash` — `(tenant, committed_hash)` 유일 제약으로 같은 파일 재확정 금지(409 `already_imported`, 확정 전에 먼저 확인). 같은 트랜잭션에서 신호 `sheets.import.committed`.

### 오류 파일

`GET imports/<id>/errors.xlsx` — 원본 제목 + 「오류」 열(`<열>: <메시지>` 를 `; ` 로 이음), 원본의 모든 줄. 글자는 문자열 칸(원본의 수식 칸도 글자로 — 수식 방지). 권한은 올린 사람, 또는 `sheets.import`+대상 쓰기 권한 보유자. 보는 사람이 읽을 수 없는 열과 시트 밖 열은 뺀다. 서명 주소(300초)는 storage 모듈 뒤 — 지금은 권한을 확인한 직접 내려받기.

### 보관

주기 작업 `sheets.purge_imports`(매일 03:40, 테넌트마다): `created_at` 이 보관 기간(`SANDCORP_KIT["SHEETS"]["IMPORT_RETENTION_DAYS"]`, 기본 7일)을 넘은 작업의 원본을 지운다(`purged_at`). 확정 전이면 `expired`. 지운 작업의 오류 파일은 404.

### 데모 — 수강생 일괄 등록

`booking/sheets.py` `STUDENT_SHEET`: 이름(필수)·연락처(phone, 필수, key)·이메일·수업(수업 이름 → 지금 학원의 수업, `not_found`), upsert, `write_scope=student.update`, `save_row = services.import_student`(바뀐 필드만 저장). 내보내기 `GET /api/students/export`, 양식 `GET /api/students/template.xlsx`. 원장은 등록, 강사는 올릴 수 있지만 줄마다 `forbidden`, 열람자는 올리기·남의 오류 파일 403, 강사는 원장이 올린 작업의 값을 못 보고(`value: ""`) 그 오류 파일은 403, 자기 오류 파일에서도 연락처·이메일 열은 빠진다.

## Spring 판

규약은 같다(같은 벡터). 모듈 `kit-sheets`(패키지 `kr.co.sandcorp.kit.sheets`), 표 `kit_sheets_importjob` 은 Flyway `V8`(Django 표와 같은 열·제약, `SchemaContractTest`). 스타터 속성 `sandcorp.kit.sheets.enabled=true`(켜는 스위치)·`import-retention-days`(기본 7)·`purge-enabled`(기본 켬 — 매일 03:40 Asia/Seoul 에 테넌트마다 보관 삭제). 엑셀은 Apache POI — 쓰기는 `SXSSFWorkbook`(임시 파일로 흘림), 읽기는 OPC 목차·공유 문자열·스타일만 POI 로 열고 시트 본문은 직접 쓴 StAX 로 읽는다(선언 크기·행 수를 값보다 먼저 보고 수식 칸을 가려낸다).

| 규약 | Spring |
|---|---|
| `SheetSpec`·`Column` | `SheetSpec<T>(key, listSpec, columns, title, keyFields, mode, saveRow, writeScope, maxRows, zone)`·`Column(header, field, type, required, choices, example, format, parse)`. 시트는 `SheetRegistry.register` 로 올린다(앱이 시작 때) — upsert 는 엔티티 `@Table(uniqueConstraints)` 에 `(tenant_id, *keyFields)` 가 있어야 등록된다 |
| `save_row` | `SaveRow<T>.save(principal, values, existing)` — 파일에 있는 열만 `values`(열 field → 저장값; 정수 `Long`·수 `BigDecimal`·날짜 `LocalDate`·일시 `Instant`) |
| `CellError` | `CellError(code, message)` — 갈래 `Rejected`, 코드는 `ROW_CODES` 중 하나 |
| 내보내기 | `SheetExport.export(spec, scopes, query)` → `FileAnswer`(호출한 쪽이 트랜잭션·테넌트 안에서 부른다). 목록 쪽 `ListSpec.export(scopes, params, paths)` 가 쪽 없이 걸러낸 모든 줄을 조각씩 읽는다. 응답은 메모리(최대 10만 줄)에서 만든 뒤 보낸다 |
| 양식 | `SheetExport.template(spec)` |
| 가져오기 | `ImportService.upload`·`getJob`·`commit`·`errorFile`·`jobJson`·`purgeExpired` + 스타터의 `KitSheetsController`(`/kit/sheets/…`, 규약의 네 길). 올리기 한도는 컨테이너 설정 `spring.servlet.multipart.max-file-size` 를 10MB 보다 크게(데모 11MB) 두고 키트가 10MB 초과를 `file_too_large` 로 거부한다 |
| 전이표 | `IMPORT`(`kit_sheets.ImportJob`) — 임대·주인 표지·회수 식은 `ImportService` 가 소유 |
| 줄 저장의 되돌림 | 줄마다·확정 전체가 JDBC savepoint 안이다(JPA 트랜잭션 관리자의 중첩 지원과 무관). DB 제약에 걸린 줄(동시 가져오기)은 Hibernate 가 트랜잭션을 롤백 전용으로 표시하므로 그 시도를 버리고 새 트랜잭션에서 한 번 더 검증한다(그 검증이 `exists` 로 읽는다) |
| 사건 | `SheetsEvents`(스타터는 `SheetsImportCommitted(jobId, specKey)` 를 Spring 이벤트로 낸다 — 확정과 같은 트랜잭션 안). 데모는 이를 구독자 그룹마다 한 번 배달한다 |
| 감사 | 줄 저장은 `via=import`·`meta.import_job`(`AuditContexts`) |

차이(이 언어에서 뜻이 없거나 이번에 안 한 것):

- privacy 모듈(`pii` 열 마스킹·`masked_value`·`reason`/`reveal` 쿼리·접속기록)은 Spring 판에 없다 — `reason`·`reveal` 쿼리는 받아 버린다.
- 사건은 Outbox `core.event` 로 발행하지 않고 Spring 이벤트로만 낸다(발행 입구는 이 판에 아직 없다).
- 두 확정이 서로 다른 스레드에서 겹치는 E3 시험(`e3_late_first_commit`·`e3_reclaimed_after_rows`)은 PostgreSQL 이 필요해 Spring CI(H2)에서는 돌리지 않는다. 같은 임대 규칙은 `late_commit`·`claim`·`purge`·`purge_race` 로 확인한다.
