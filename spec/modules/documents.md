# documents — 문서 PDF 발행 (M10, `kit_documents`)

견적서·정산서 같은 문서를 **번호를 받아 PDF 로** 만들어 파일 저장소(`storage`)에 둔다. 템플릿은 코드 저장소에서만 오고, 데이터는 발행 때의 스냅숏으로 남는다. HTTP 규약: [`openapi/documents.yaml`](../openapi/documents.yaml). 렌더러(WeasyPrint)는 extra `[documents]` 이고 **자식 프로세스에서만** import 한다 — 부모(웹·일꾼)는 WeasyPrint 를 적재하지 않는다.

## 렌더링 경계

PDF 는 부모가 자식(`python -I render_child.py`)에 stdin JSON `{html, files, static_root, memory_mb, cpu_seconds}` 을 주고, stdout 으로 JSON 머리 한 줄 + PDF 바이트를 받아 만든다. 머리: `{ok, pages, fonts, refused}`.

| 한도 | 값 |
|---|---|
| 시간 | 30초(`DOCUMENTS.RENDER_TIMEOUT`) — 넘으면 자식의 프로세스 그룹 전체를 죽인다(손자 포함) |
| 메모리 | 512MB(`DOCUMENTS.RENDER_MEMORY_MB`, `RLIMIT_AS`) |
| 출력 | PDF 50MB 이하이고 머리가 `%PDF-` 여야 한다 |
| 환경 | 허용 목록(`PATH`·`LANG`·가상환경 등)만 — 비밀 환경 변수는 자식에 가지 않는다 |
| 네트워크 | 자식의 소켓 생성·`create_connection`·`getaddrinfo` 를 막는다 |

실패는 모두 `RenderFailed(reason)`(500)이다. `reason` ∈ `timeout`·`memory`·`crashed`·`render_error`·`output`(자식 출력이 PDF 가 아님)·`font_fallback`(허용 글꼴 밖의 글꼴이 쓰임)·`file`·`unavailable`(WeasyPrint 없음). 오류에는 템플릿·데이터 조각을 싣지 않는다.

### 바깥 자원 정책

HTML 이 부르는 바깥 자원은 둘뿐이다. 그 밖(`file:`·`http(s):`·`data:`·상대 경로·`//` 등)은 **거부하고 렌더는 계속**한다(자원만 빠진다). 거부한 횟수는 `refused` 로 보고한다.

- `kit-static:<상대 경로>` — 키트 정적 폴더(`kit_documents/`) 안의 글꼴·이미지. 경로를 정규화하고 `realpath` 로 푼 뒤 폴더 접두어와 비교한다(`..`·심볼릭 링크로 벗어나지 못한다).
- `kit-file:<ULID 26자>` — 부모가 발행 때 읽어 준 이미지 바이트(PNG·JPEG·GIF). 부모가 같은 테넌트·`ready`·이미지 형식·읽기 권한을 확인한 파일만 자식에게 간다. 자식은 저장소에 접근하지 않는다.

### 글꼴

Pretendard(Regular·Bold OTF, SIL OFL)를 휠에 내장하고 `kit-static:` 으로 쓴다. 쓰인 글꼴 계열이 허용 목록(`DOCUMENTS.ALLOWED_FONTS`, 기본 `Pretendard`·`NotoSansKR`) 밖이거나 글꼴이 하나도 안 쓰이면 `font_fallback` 이다 — 시스템 글꼴로 조용히 바뀐 PDF 를 만들지 않는다. 글꼴은 PDF 에 임베드된다.

## 템플릿

`DocumentTemplate(key, version, html, number_prefix, title="", css="", number_format="{prefix}-{year}-{seq:04d}", required=(), file_fields=())`. 등록은 앱 적재 때(`ready` 가 부르는 모듈 최상위)만 `template(...)` 으로 한다. 같은 `(key, version)` 을 다른 내용으로 다시 등록하면 `RegistryConflict`. 이미 발행한 문서는 자기 `template_version` 으로 다시 그릴 수 있어야 하므로 옛 판을 지우지 않는다. 앱이 같은 key 의 더 높은 판을 등록해 내장 템플릿을 바꾼다.

- `key` 는 `[a-z][a-z0-9_]*`, `number_prefix` 는 대문자·숫자 8자 이내, 번호는 영문·숫자·`.`·`_`·`-` 40자 이내. `number_format` 은 `{prefix}`·`{year}`·`{seq}` 를 쓰고 `{seq` 가 꼭 있어야 한다.
- HTML 은 Django 템플릿 엔진(자동 이스케이프)으로 그린다. 문맥: `data`(발행 데이터), `doc`(`number`·`date`·`type`). 값이 없으면 빈 칸이다. 필터: `won`(`15000` → `15,000원`)·`count`·`line_total`·`lines_total`·`sum_of`·`kit_file`(ULID → `kit-file:` 주소, 모양이 틀리면 빈 문자열). 필터는 예기치 않은 입력에도 예외를 올리지 않고 빈 문자열을 돌려준다.
- `data` 는 JSON 객체여야 하고 직렬화 256KB 이하. `required` 칸이 없거나(`null`·`""`·`[]` 포함) `file_fields` 칸이 ULID 가 아니면 `InvalidArgs`(400) — `fields` 에 칸 이름만 싣는다(값은 싣지 않는다).
- 내장: `quote`(견적서, 접두어 `Q`, 필수 `customer`·`issuer`·`lines`, 파일 칸 `logo`)·`settlement`(정산서, 접두어 `S`, 필수 `period`·`issuer`·`lines`, 파일 칸 `logo`). `lines` 의 견적 줄은 `{name, qty, unit_price}`, 정산 줄은 `{target, payment_count, gross, refunded, fee, payout}`.

## 모델 `Document`

`TenantScoped`. `id`(ULID)·`type`(템플릿 key)·`key`(멱등 키)·`year`·`seq`·`number`·`ref`(앱이 찾는 값)·`template_version`·`data`(JSON 스냅숏, secret)·`status`·`file`(`StoredFile`)·`sha256`·`pages`·`render_attempts`·`render_error`·`created_by`·`created_at`·`issued_at`·`void_at`·`void_reason`.

- 유일: `(tenant, key)`·`(tenant, type, number)`·`(tenant, type, year, seq)`.
- `data` 는 금액·이름이 들어갈 수 있어 기록·내보내기에서 가리고, HTTP 목록·상세에 싣지 않는다.
- `file` 은 purpose `documents`(application/pdf, 20MB, 쓰기 `documents.issue`, 읽기 `documents.read`, 보존 5년)다.

### 전이표

`draft`(번호를 받음, PDF 없음) → `issued`(PDF·해시 있음), `draft`·`issued` → `void`(번호는 남고 다시 쓰이지 않는다). 표: [`vectors/documents/transitions.json`](../vectors/documents/transitions.json). 상태는 조건부 UPDATE 로만 쓴다.

## 발행 `issue(principal, type, data, *, key, ref="")`

세 걸음이다.

1. **번호** — 데이터·파일 권한을 확인한 뒤, 테넌트 행 잠금 아래서 같은 멱등 키가 있으면 그것을, 없으면 `(type, 연도)` 의 다음 번호로 `draft` 를 저장한다. 연도는 설정 시간대(`TIME_ZONE`)의 발행 시각 기준이다. 동시 발행에도 번호가 겹치지 않는다.
2. **렌더** — 트랜잭션 **밖**에서 자식 프로세스로 PDF 를 만든다(몇 초 걸릴 수 있다).
3. **저장** — `storage.put_bytes` 로 PDF 를 두고 조건부 UPDATE(`draft → issued`)로 해시·파일·쪽 수·시각을 쓴 뒤 `documents.document.issued` 를 낸다. 다른 일꾼이 먼저 끝냈거나 그 사이 무효가 됐으면 방금 둔 파일을 지우고 현재 문서를 따른다.

- **멱등**: 같은 `key` 의 되풀이는 같은 문서를 돌려준다. 같은 키에 다른 종류·다른 데이터면 `DocumentConflict(reason=key)`. 무효 처리된 문서의 키는 `reason=void`.
- **렌더 실패**: `RenderFailed` 를 올리고 문서는 번호를 가진 `draft` 로 남는다(번호가 건너뛰어도 비지 않는다 — 무효 문서와 같은 취급). `render_attempts` 가 올라가고 `render_error` 에 `reason` 이 남는다.

## 다시 그리기

같은 `key` 로 `issue` 를 다시 부르면 이어서 만든다. 그 밖에 `retry_render(principal, id)`(`documents.issue`, HTTP `POST documents/<id>/retry`), 주기 작업 `documents.render.retry`(10분마다, 테넌트별, 놓친 회차는 건너뜀), 관리 명령 `kit_documents retry [--tenant <slug>] [--force]` 가 있다. 자동 재시도는 만든 지 5분 지난 `draft` 만, 시도 5회까지다. 상한을 넘은 것은 `stuck` 으로만 세고 `--force`·`retry_render` 만 다시 그린다. 재시도 일꾼의 권한 확인은 발행 때 끝났다(서버 일).

`kit_documents check` 는 내장 글꼴로 한 쪽을 그려 렌더러가 도는지 본다.

## 무효 `void(principal, id, reason)`

`documents.void`. 사유 필수(200자 이내). 번호·PDF 는 남고 내려받기는 `DocumentConflict(reason=state)` 가 된다. 이미 무효면 그대로. `documents.document.voided` 를 낸다. **재발행(reissue)·`signed` 상태는 이 규약 밖**이다(전자서명 K29 가 더한다).

## 이벤트

`documents.document.issued`(`document`·`type`·`number`·`sha256`)·`documents.document.voided`(`document`·`type`·`number`). 규약: [`events.md`](../events.md).

## 스코프·권한

| 스코프 | 뜻 |
|---|---|
| `documents.issue` | 발행·다시 그리기 |
| `documents.read` | 목록·상세·내려받기 |
| `documents.void` | 무효 |

로그인이 없으면 401, 스코프가 없으면 본문과 무관하게 403, 다른 테넌트의 문서는 404. 내려받기는 `storage` 의 서명 주소(5분)이고 그 파일 purpose 의 읽기 스코프도 본다. 데모: admin 이 `documents.*`, staff 가 `documents.issue`·`documents.read`.

## 설정 점검

`kit_documents.E001`(storage·audit 앱이 없음)·`W001`(weasyprint 가 깔려 있지 않음 — 발행이 `unavailable` 로 실패한다).

## 오류

`render_failed`(500)·`unknown_template`(400)·`document_conflict`(409, `reason` ∈ state·void·key·number). 표: [`core.md`](core.md) 「오류 계약표」.

## 비밀·개인정보

`data` 스냅숏·PDF 안의 금액·이름은 오류 본문·로그·`repr`·이벤트 payload·HTTP 목록에 나가지 않는다. 렌더 실패 응답에는 `reason` 만 싣는다. 자식 프로세스에는 비밀 환경 변수가 가지 않고 네트워크가 막혀 있다.

## 시험·벡터

- [`vectors/documents/render.json`](../vectors/documents/render.json) — 내장 견적서·정산서의 글자(pypdf 추출)·쪽 수·글꼴. 마크업 값은 이스케이프되어 글자로 나온다.
- [`vectors/documents/boundary.json`](../vectors/documents/boundary.json) — 바깥 자원 정책 사례(`file:`·메타데이터 주소·`data:`·CSS `@import`·경로 탈출·주지 않은 저장 파일): 결과에 그 내용이 없고 요청이 0.
- [`vectors/documents/transitions.json`](../vectors/documents/transitions.json) — 전이표.
- 시간·메모리·출력 한도는 가짜 자식(`documents_echo_child.py`)으로, 실제 WeasyPrint 는 세션 시작 때 한 번 그린 결과로 시험한다. 번호 경합은 PostgreSQL·MySQL 에서 시험한다(SQLite 는 행 잠금이 없다).

## 데모(booking-settlement)

`POST /api/bookings/<id>/quote` — 예약의 수업·수강료로 견적서를 발행한다(예약마다 한 장, 멱등 키 `quote:<예약 id>`). `POST /api/settlements/<기간 id>/document` — **마감한** 정산 기간의 줄로 정산서를 발행한다(멱등 키 `settlement:<기간 id>`, 마감 전은 409, 정산 읽기 권한 `payments.settle_read` 필요). 데이터는 서버가 원본에서 만들고 클라이언트의 금액은 받지 않는다.

## 범위 밖

재발행·`signed` 상태·전자서명(K29), 문서 수정, 템플릿 화면 편집, 사용자 제공 HTML·CSS, 글꼴 서브셋 최적화.
