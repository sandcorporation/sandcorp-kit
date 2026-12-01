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
- `key_fields`·`mode`·`parse`·`save_row`·등록부는 가져오기(K17)에서 더한다.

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
- privacy 마스킹은 privacy 모듈(M13) 뒤에 더한다.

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
| `phone` | `010-0000-1234`·`02-1234-5678`(모르는 길이는 그대로) | 같음 |

빈 값(`None`·`""`)은 빈 칸. xlsx 에 쓸 수 없는 제어 글자는 지운다.

### 수식 방지

- xlsx: 글자 칸은 언제나 문자열 칸(`data_type='s'`) — `=1+1` 도 수식이 되지 않는다.
- CSV: `=`·`+`·`-`·`@`·탭·CR 로 시작하는 글자 값(제목 포함) 앞에 `'`. 수 열의 음수는 수로 쓰므로 붙이지 않는다.

벡터: `spec/vectors/sheets/export-cells.json`.

## 양식

`template_response(spec)` — 데모 `GET /api/bookings/template.xlsx`. 제목 줄 + 예시 줄(`example`) + `choice`·`bool` 열의 드롭다운(데이터 유효성, 2행~끝). 모든 열을 담는다(필드 공개와 무관 — 값이 없다).

## 가져오기 (K17)

`ImportJob`·올리기 제한·미리보기·확정·오류 파일·`sheets.import.committed` 는 K17 에서 쓴다(설계 M7).
