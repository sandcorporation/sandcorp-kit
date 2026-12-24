# documents — 문서 PDF 발행 (M10, `kit_documents`)

견적서·정산서 같은 문서를 **번호를 받아 PDF 로** 만들어 파일 저장소(`storage`)에 둔다. 템플릿은 코드 저장소에서만 오고, 데이터는 발행 때의 스냅숏으로 남는다. HTTP 규약: [`openapi/documents.yaml`](../openapi/documents.yaml). 렌더러(WeasyPrint)는 extra `[documents]` 이고 **자식 프로세스에서만** import 한다 — 부모(웹·일꾼)는 WeasyPrint 를 적재하지 않는다.

## 렌더링 경계

PDF 는 부모가 자식(`python -I render_child.py`)에 stdin JSON `{html, files, static_root, memory_mb, cpu_seconds}` 을 주고, stdout 으로 JSON 머리 한 줄 + PDF 바이트를 받아 만든다. 머리: `{ok, pages, fonts, refused}`.

자식은 Linux 에서 **미리 띄운 렌더러**(`python -I render_child.py --serve`, 부모 프로세스마다 하나)가 렌더링마다 `fork` 해 만든다. 렌더러는 처음 렌더링 때 뜨고 WeasyPrint 를 적재해 둔다(자식마다 하던 파이썬 기동·WeasyPrint import·글꼴 설정 읽기 0.4~1초가 렌더링 한 번 약 0.06초로 준다). 갈라진 자식은 새로 띄운 자식과 같은 일을 한다 — 새 세션(프로세스 그룹째 죽일 수 있다), 아래 한도, 소켓 막기, 같은 입출력. 렌더러는 자식과 같은 환경 허용 목록으로 뜨고, 부모가 끝나면(제어 소켓이 닫히면) 끝난다. 죽었으면 다음 렌더링이 새로 띄운다. `DOCUMENTS.RENDER_FORKSERVER = False` 이거나 Linux 밖이면 렌더링마다 새로 띄운다.

| 미리 띄운 렌더러의 비용(측정, Python 3.14·WeasyPrint) | 값 |
|---|---|
| 기동 | CPU 약 0.5초(WeasyPrint import + 고정 문서 렌더 한 번), 처음 렌더링 한 번에 붙는다 |
| 상주 메모리 | RSS 약 60~76MB — 렌더링하는 프로세스(웹 워커·일꾼)마다 하나 |
| 그 밖 | 렌더러만의 fontconfig 캐시 폴더(임시 폴더, 0700, 렌더러가 끝날 때 지운다) |

글꼴 부분집합은 WeasyPrint 가 `libharfbuzz-subset`(Debian·Ubuntu `libharfbuzz-subset0`)이 있으면 HarfBuzz 로, 없으면 fontTools 로 만든다. 내장 글꼴(Pretendard CFF)에서 렌더링 한 번이 약 0.03초 대 0.5초라 운영 이미지(`ops/django/Dockerfile`)와 CI 는 그 라이브러리를 깐다. PDF 의 글자·쪽·글꼴 이름은 같다.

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
- 내장: `contract`(계약서, 접두어 `C`, 필수 `title`·`customer`·`issuer`·`clauses`(문자열 목록), 선택 `period`·`amount`·`note`, 파일 칸 `logo`)·`quote`(견적서, 접두어 `Q`, 필수 `customer`·`issuer`·`lines`, 파일 칸 `logo`)·`settlement`(정산서, 접두어 `S`, 필수 `period`·`issuer`·`lines`, 파일 칸 `logo`). `lines` 의 견적 줄은 `{name, qty, unit_price}`, 정산 줄은 `{target, payment_count, gross, refunded, fee, payout}`.

## HTTP

`ninja` extra 가 있어야 한다. `api.add_router("kit/documents/", sandcorp_kit.documents.http.router(<요청 → 주체>))` 하나에 발행자 길과 서명자 길이 모두 있다([`core.md`](core.md) 「HTTP(django-ninja)」). 서명자 길은 앱 `NinjaAPI` 의 전역 `auth`·`throttle` 을 물려받지 않고 CSRF 를 걸지 않으며, 성공 응답에 `Cache-Control: no-store`·`Referrer-Policy: no-referrer`·`X-Robots-Tag: noindex` 를 싣는다. 열람 증표는 `X-Sign-Access` 머리로 받는다(없으면 403). PDF 두 길과 서명 화면(HTML + CSP)은 JSON 이 아닌 직접 응답이다. 앱 뷰가 같은 모양을 내려면 `documents.serialize.document_json`·`request_json`(ninja 없이 import)을 쓴다.

## 모델 `Document`

`TenantScoped`. `id`(ULID)·`type`(템플릿 key)·`key`(멱등 키)·`year`·`seq`·`number`·`ref`(앱이 찾는 값)·`template_version`·`data`(JSON 스냅숏, secret)·`status`·`file`(`StoredFile`)·`sha256`·`pages`·`render_attempts`·`render_error`·`created_by`·`created_at`·`issued_at`·`void_at`·`void_reason`.

- 유일: `(tenant, key)`·`(tenant, type, number)`·`(tenant, type, year, seq)`.
- `data` 는 금액·이름이 들어갈 수 있어 기록·내보내기에서 가리고, HTTP 목록·상세에 싣지 않는다.
- `file` 은 purpose `documents`(application/pdf, 20MB, 쓰기 `documents.issue`, 읽기 `documents.read`, 보존 5년)다.

`revision`(정수, 기본 1)은 같은 번호로 PDF 를 다시 그릴 때(`reissue`) 오른다 — 서명 요청이 묶인 판을 구별한다.

### 전이표

`draft`(번호를 받음, PDF 없음) → `issued`(PDF·해시 있음), `issued` → `issued`(`reissue`, 판이 오름), `issued` → `signed`(서명 완료본이 만들어짐), `draft`·`issued` → `void`(번호는 남고 다시 쓰이지 않는다, 서명을 마친 문서는 무효로 하지 않는다). 표: [`vectors/documents/transitions.json`](../vectors/documents/transitions.json). 상태는 조건부 UPDATE 로만 쓴다.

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

`documents.void`. 사유 필수(200자 이내). 번호·PDF 는 남고 내려받기는 `DocumentConflict(reason=state)` 가 된다. 이미 무효면 그대로. `documents.document.voided` 를 낸다. 무효가 되면 그 문서의 열린 서명 요청은 모두 `expired` 가 된다.

## 재발행 `reissue(principal, id)`

`documents.issue`. 서명 전의 `issued` 문서를 같은 데이터·템플릿 판으로 다시 그려 새 판으로 바꾼다 — 번호는 그대로, `revision` +1, `sha256`·`file` 이 새 PDF 가 된다(조건부 UPDATE, 같은 판에서 동시에 불러도 한 번만). 그 문서에 묶인 열린 서명 요청은 모두 무효(`expired`)가 된다. 렌더가 실패하면 `RenderFailed` 이고 문서는 옛 판 그대로다. 서명을 마친(`signed`)·`draft`·`void` 문서는 `DocumentConflict(reason=state)`. `documents.document.reissued` 를 낸다. HTTP 는 없다(서버 코드가 부른다).

## 전자서명 (K29)

링크를 받은 연락처를 쥔 사람이 **코드를 확인하고 서명**한 기록을 남기는 간이 전자서명이다. 서명자의 **실명 신원 확인이 아니고 공동인증서 기반 전자서명도 아니다** — 동의 문구·증적 쪽·`verify` 보고서에 그대로 적는다(`signing.LIMITS_TEXT`).

### 모델

- `SignRequest`(`TenantScoped`): `document`·`document_sha256`·`document_revision`(요청이 묶인 판)·`signer_name`(secret)·`signer_contact`(정규화한 값, secret)·`contact_kind`(`email`·`phone`)·`token_hash`(유일)·`status`·`expires_at`·`code_hash`·`code_expires_at`·`code_failures`(누적 오류)·`code_sends`·`code_window_start`(시간당 재발송 계수)·`code_verified_at`·`access_hash`·`access_expires_at`(열람 증표)·`served_at`·`viewed_at`·`decided_at`·`completed_file`·`completed_sha256`·`completed_at`·`complete_attempts`·`download_hash`·`download_expires_at`·`delivery_message_id`·`delivered_at`(교부 기록)·`downloads`·`created_by`·`created_at`. 토큰·코드·열람 증표·내려받기 링크는 모두 해시로만 저장한다.
- `Signature`: `request`(1:1)·`method`(`draw`·`typed`)·`image`(`StoredFile`, `draw` 만)·`typed_name`·`ip`·`user_agent`·`signed_at`·`consent_text`·`consent_version`·`document_sha256`·`contact_verified_at`. 이미지는 purpose `document_signatures`(image/png, 200KB 이하, 쓰기 `documents.sign`, 읽기 `documents.read`, 보존 5년).

### 전이표 — `SignRequest`

`sent` → `viewed`(문서를 서버가 내준 순간), `viewed` → `signed`, `sent`·`viewed` → `declined`·`expired`·`locked`. 끝 상태(`signed`·`declined`·`expired`·`locked`)에서 나가는 길은 없다. 표: [`vectors/documents/sign_transitions.json`](../vectors/documents/sign_transitions.json). 상태는 조건부 UPDATE 로만 쓴다.

### 흐름

1. **요청** `request_signature(principal, document_id, *, signer_name, signer_contact, ttl_days=7)` — `documents.sign`. `issued` 문서만, 지금 판(`sha256`·`revision`)에 묶인다. 같은 문서의 열린 요청은 무효가 된다(한 번에 하나). 유효 기간 1~30일(밖이면 `InvalidArgs`). 연락처는 이메일 또는 전화(E.164 로 정규화)다. 링크는 **notify 로 서명자에게만** 간다 — 돌려주는 값·HTTP 응답·감사 기록·이벤트에 토큰이 없다.
2. **코드 발송** `send_code(token)` — 서명자 연락처로 6자리 코드를 보낸다. 코드는 해시(`HMAC`)로만 저장하고 5분 유효, 새로 보내면 앞 코드는 무효다. 재발송은 시간당 3회(넘으면 `reason=rate_limited`).
3. **코드 확인** `verify_code(token, code)` — 맞으면 열람 증표(접근 토큰, 30분, `X-Sign-Access` 머리로 보낸다)를 준다. 틀린 횟수는 누적해 **5회**에서 `locked`(`reason=locked`). 코드를 안 보냈으면 `reason=no_code`, 만료면 `reason=expired`.
4. **열람** `serve_document(token, access)` — 서명할 문서(요청에 묶인 판의 PDF)를 내준다. 이 순간 `sent → viewed`·열람 시각이 남는다. 서버가 저장소에서 읽은 PDF 의 해시가 요청의 해시와 다르면 `reason=tampered`.
5. **서명** `sign(token, access, *, method, consent_accepted, consent_version, image="", typed_name="", ip, user_agent)` — 열람을 마친(`viewed`) 요청만(`reason=not_viewed`). 동의 체크(`consent` 가 참)와 현재 동의 문구 판이 맞아야 한다. `draw` 는 PNG(매직 바이트 확인, 200KB 이하), `typed` 는 이름 문자열. 서명이 한 트랜잭션에서 `viewed → signed` 가 되고 `Signature` 가 쌓인다. 문서 판이 그 사이 바뀌었으면 `reason=stale`.
6. **완료본** `complete(request_id)` — 원본 PDF 에 서명 쪽·증적 쪽(요청·코드 확인·열람·동의·서명 시각, 원본 해시, 확인 방식, 한계 문구)을 붙여(pypdf) 새 PDF 와 해시를 만들고 `StoredFile` 로 둔 뒤, 문서를 `signed` 로 쓰고 `documents.sign.completed` 를 낸다. 실패하면 요청은 `signed` 인 채 완료본만 비어 있고 주기 작업이 이어서 만든다(시도 5회까지).
7. **교부** `deliver(request_id)` — 완료본 내려받기 링크(30일, 해시로만 저장)를 서명자에게 notify 로 보낸다. 한 요청에 한 번(`delivered_at` 이 교부 기록).
8. **거절** `decline(token, access)` — `declined`.

링크는 `<tenant_id>.<request_id>.<secret>` 모양이고 해시로만 저장한다. 입장 때 먼저 토큰의 테넌트로 `with_tenant` 를 열고 해시를 상수 시간으로 견준다. **모든 틀린 입장(모양·테넌트·요청·해시·바깥 테넌트 문맥과 불일치)은 같은 `NotFound`** 이고 `SecurityEvent`(`documents.sign`, `reason` 만)를 남긴다.

### 감사 사슬

요청·코드 확인·열람·서명·거절·만료·잠김·완료마다 `documents.sign.<행동>`(대상 `documents.signrequest`)이 감사 변경 기록으로 쌓인다. 만료는 기한·낡음뿐 아니라 요청 교체·다시 발행·무효·형제 요청의 서명으로 닫힐 때도 요청마다 한 줄이다(같은 `_close` 한 길 — 링크·코드 알림 본문도 같이 비운다). 값은 해시·시각·판 번호뿐이다(이름·연락처·코드·서명 이미지 없음). 서명 요청은 `HASH_CHAIN` 이 켜져 있어야 만들 수 있고(꺼져 있으면 `FeatureUnavailable` — 증적을 사슬에 남길 수 없는 서명은 받지 않는다) 기록은 사슬로 이어진다.

### 만료·정리

주기 작업 `documents.sign.sweep`(10분마다, 테넌트별)가 ① 기한이 지난 열린 요청을 `expired` 로 ② 완료본이 비어 있는 `signed` 요청의 완료본을 이어서 ③ 교부를 못 한 요청의 교부를 다시 시도한다. 관리 명령 `kit_documents sweep [--tenant <slug>]` 도 같다. 끝 상태가 된 요청의 notify 메시지는 본문·제목·변수를 지운다(링크·코드가 남지 않게; 끝나지 않은 메시지는 건드리지 않는다).

### 증거 검증 `kit_documents verify <파일> [--request <id>] [--tenant <slug>]`

파일(완료본 PDF)의 SHA-256 으로 요청을 찾아(또는 `--request`) 항목별로 `ok`/`FAIL` 을 낸다: 서명 완료·완료본 해시(파일 = 기록)·보관한 완료본(저장소 = 기록)·원본 해시(원본·요청·서명·문서가 모두 같음)·감사 기록(요청·코드 확인·열람·서명·완료)·감사 기록의 완료본 해시·감사 해시 사슬. 하나라도 실패하면 종료 코드 1. 마지막에 한계 문구를 적는다.

감사 보관 기간(`AUDIT.RETENTION`, audit.md 「보관 기간」)을 둔 앱에서, 그 일의 시각(요청·코드 확인·열람·서명·완료)이 `지금 − 보관 기간` 보다 앞서면 그 감사 행이 없어도 실패로 치지 않고 「보관 기간이 지나 지워져 확인하지 않음」을 적는다(완료 행이 없으면 「감사 기록의 완료본 해시」도 같다). 기간 안의 일의 행이 없으면 그대로 실패다. 감사 행까지 증거로 남겨야 하는 앱은 보관 기간을 계약 보존 기간보다 길게 둔다 — 파기한 뒤에 기간을 늘리면 이미 지워진 행은 다시 「빠짐」으로 보인다.

### 오류

새 오류 클래스는 없다. `DocumentConflict`(409)의 `reason`: `state`(문서·요청이 이 일을 할 상태가 아님)·`closed`(끝난 요청)·`expired`(기한·코드 만료)·`stale`(문서 판이 바뀜)·`locked`(코드 5회 실패)·`rate_limited`(재발송 한도)·`no_code`(코드를 먼저 보내야 함)·`not_viewed`(열람 전 서명)·`tampered`(저장된 PDF 해시가 기록과 다름). 입장 실패는 `NotFound`(404), 입력이 틀리면 `InvalidArgs`(400).

### 설정

`SANDCORP_KIT["DOCUMENTS"]["SIGN_BASE_URL"]` — 서명 링크의 바탕 주소(`https://…`, 끝에 `/` 없음). 링크는 `{SIGN_BASE_URL}/sign/<토큰>/page`, 완료본은 `{SIGN_BASE_URL}/completed/<토큰>`.

## 이벤트

`documents.document.issued`(`document`·`type`·`number`·`sha256`)·`documents.document.voided`(`document`·`type`·`number`)·`documents.document.reissued`(`document`·`type`·`number`·`sha256`·`revision`)·`documents.sign.completed`(`request`·`document`·`number`·`document_sha256`·`completed_sha256`). 규약: [`events.md`](../events.md).

## 스코프·권한

| 스코프 | 뜻 |
|---|---|
| `documents.issue` | 발행·다시 그리기 |
| `documents.read` | 목록·상세·내려받기 |
| `documents.void` | 무효 |
| `documents.sign` | 서명 요청·요청 조회·완료본 주소 |

로그인이 없으면 401, 스코프가 없으면 본문과 무관하게 403, 다른 테넌트의 문서는 404. **서명자 길(`sign/<token>…`·`completed/<token>`)은 로그인·스코프가 없고 토큰이 입장권이다.** 내려받기는 `storage` 의 서명 주소(5분)이고 그 파일 purpose 의 읽기 스코프도 본다. 데모: admin 이 `documents.*`(서명 포함), staff 가 `documents.issue`·`documents.read`(서명 요청은 못 한다).

## 설정 점검

`kit_documents.E001`(storage·audit 앱이 없음)·`W001`(weasyprint 가 깔려 있지 않음 — 발행이 `unavailable` 로 실패한다)·`W002`(notify 앱이 없음 — 서명 링크를 보낼 수 없다)·`W003`(`SIGN_BASE_URL` 이 없거나 `https://` 가 아니거나 끝에 `/` 가 있음)·`W004`(감사 `HASH_CHAIN` 이 꺼져 있음 — 서명 요청이 `FeatureUnavailable` 로 거부된다)·`W005`(pypdf 가 깔려 있지 않음 — 완료본을 만들 수 없다).

## 오류

`render_failed`(500)·`unknown_template`(400)·`document_conflict`(409, `reason` ∈ state·void·key·number·closed·expired·stale·locked·rate_limited·no_code·not_viewed·tampered). 표: [`core.md`](core.md) 「오류 계약표」.

## 비밀·개인정보

`data` 스냅숏·PDF 안의 금액·이름은 오류 본문·로그·`repr`·이벤트 payload·HTTP 목록에 나가지 않는다. 서명 토큰·코드·연락처·서명 이미지도 오류 본문·로그·`repr`·감사 기록·이벤트·발행자 HTTP 응답에 나가지 않는다(연락처는 가린 힌트만). 렌더 실패 응답에는 `reason` 만 싣는다. 자식 프로세스에는 비밀 환경 변수가 가지 않고 네트워크가 막혀 있다.

## 시험·벡터

- [`vectors/documents/render.json`](../vectors/documents/render.json) — 내장 견적서·정산서의 글자(pypdf 추출)·쪽 수·글꼴. 마크업 값은 이스케이프되어 글자로 나온다.
- [`vectors/documents/boundary.json`](../vectors/documents/boundary.json) — 바깥 자원 정책 사례(`file:`·메타데이터 주소·`data:`·CSS `@import`·경로 탈출·주지 않은 저장 파일): 결과에 그 내용이 없고 요청이 0.
- [`vectors/documents/transitions.json`](../vectors/documents/transitions.json)·[`sign_transitions.json`](../vectors/documents/sign_transitions.json) — 전이표(문서·서명 요청).
- 시간·메모리·출력 한도는 가짜 자식(`documents_echo_child.py`)으로, 실제 WeasyPrint 는 세션 시작 때 한 번 그린 결과로 시험한다. 번호 경합은 PostgreSQL·MySQL 에서 시험한다(SQLite 는 행 잠금이 없다).

## 데모(booking-settlement)

`POST /api/bookings/<id>/quote` — 예약의 수업·수강료로 견적서를 발행한다(예약마다 한 장, 멱등 키 `quote:<예약 id>`). `POST /api/settlements/<기간 id>/document` — **마감한** 정산 기간의 줄로 정산서를 발행한다(멱등 키 `settlement:<기간 id>`, 마감 전은 409, 정산 읽기 권한 `payments.settle_read` 필요). 데이터는 서버가 원본에서 만들고 클라이언트의 금액은 받지 않는다.

`POST /api/bookings/<id>/contract` — 예약의 수업·수강료로 **수강 계약서**(`contract`)를 발행하고(멱등 키 `contract:<예약 id>`) 수강생에게 서명을 요청한다(이메일이 있으면 이메일, 없으면 전화; 둘 다 없으면 409). 서명 요청 권한(`documents.sign`)이 없으면 문서도 만들지 않고 403. 서명 전에 되풀이하면 새 링크로 다시 요청하고 앞 링크는 무효가 되며, 서명을 마친 계약서는 409. 응답은 `{document, sign_request}` — 링크·코드는 수강생에게만 간다. 수강생은 로그인 없이 `/kit/documents/sign/<토큰>/page` 에서 코드 확인 → 동의 → 서명하고 완료본을 메일 링크로 받는다.

## 범위 밖

공동인증서 등 인증서 기반 전자서명, 외부 전자계약 서비스, 서명 위치 지정(서명은 증적 쪽에 붙는다), 문서 수정, 템플릿 화면 편집, 사용자 제공 HTML·CSS, 글꼴 서브셋 최적화.
