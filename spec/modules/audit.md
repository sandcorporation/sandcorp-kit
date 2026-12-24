# audit — 감사 로그·변경 이력

벡터: [`vectors/audit/`](../vectors/audit/).
HTTP 규약: [`openapi/audit.yaml`](../openapi/audit.yaml). 이벤트: 없음(감사가 이벤트의 끝).

## 설정

```python
SANDCORP_KIT = {
    "AUDIT": {
        "HASH_CHAIN": True,                  # 기본 False. 켜면 행마다 앞 행 해시를 잇는다
        "TRUSTED_PROXIES": ["10.0.0.0/8"],   # 기본 []. 요청 IP 를 `X-Forwarded-For` 에서 읽을 프록시(CIDR)
        "IP_STORAGE": "raw",                 # 기본 raw. raw · truncate · hash · omit (「요청 IP」)
        "RETENTION": "2y",                   # 기본 없음(지우지 않는다). 「보관 기간」
    },
}
MIDDLEWARE = [
    ...,
    "sandcorp_kit.audit.middleware.AuditMiddleware",   # TenantMiddleware 앞
    "sandcorp_kit.core.middleware.TenantMiddleware",
]
```

## 데이터 모델

### AuditEvent

업무 변경과 보안 기록이 **한 표**(`kit_audit_event`)를 쓰고 `kind` 로 가른다. 추가만 한다(수정·삭제 API 없음).
저장한 행을 다시 `save`·`delete` 하거나 질의 집합의 `update`·`delete`·`bulk_update`·`update_or_create`·
`bulk_create(update_conflicts=True)` 를 부르면 `AuditImmutable`(코드 오류, HTTP 로 나가지 않는다)이다. 지우는 길은
「보관 기간」 하나다. 막는 것은 ORM 의 일반 길이고, SQL 로 직접 고치거나 지운 것은 「해시 사슬」의 검사가 찾는다.

| 필드 | 타입 | 규칙 |
|---|---|---|
| `id` | ULID(26) | |
| `kind` | `change`·`security` | `change` = 업무 변경, `security` = 보안 기록(`SecurityEvent`) |
| `tenant` | Tenant id \| null | 테넌트를 정하기 전의 거부(`tenant_mismatch`)는 null. DB FK 제약 없음(아래 「두 저장 경로」) |
| `at` | 시각(마이크로초) | 행을 만든 때 |
| `actor_sub`·`actor_kind`·`actor_display` | 문자열 | 감사 문맥의 주체(`Principal.sub`·`kind`·`display`). 문맥이 없으면 `""`·`system`·`""`, 요청인데 로그인이 없으면 `""`·`anonymous`·`""` |
| `via` | `web`·`api`·`mcp`·`ai`·`job`·`import` | 주체의 `via`. 문맥 없음 → `job`, 익명 요청 → `web` |
| `action` | `<자원>.<동작>` | 업무 변경은 `<label>.created`·`.updated`·`.deleted` 또는 서비스가 정한 이름. 보안 기록은 거부된 스코프(`booking.confirm`) 또는 `tenant.resolve`·`request.denied` |
| `target_type`·`target_id` | 문자열 | `track` label 과 pk 문자열. 없으면 `""` |
| `changes` | `{필드: [이전, 이후]}` | 바뀐 필드만. 만들 때 이전 `null`, 지울 때 이후 `null`. `secret` 필드는 `["***","***"]` |
| `meta` | JSON 객체 | MCP 호출 감사(`mcp.tool.called`)의 `args` 는 `MCP["AUDIT_ARGS"]` 로 값을 남길 키를 정하고 나머지는 `{"len": n}`(mcp.md 「감사 인자 제한」). 보안 기록은 `reason`(거부 까닭 코드)을 담는다. `secret` 필드 이름의 키는 값이 `***` 로 바뀐다. AI 초안이면 `ai_draft`(M5) |
| `request_id` | 문자열 | 감사 문맥의 요청 id |
| `ip` | 문자열(45자 이하) | 요청 IP — 「요청 IP」 의 규칙으로 읽고 `IP_STORAGE` 로 **줄인** 값. 요청 밖 문맥은 `""` |
| `result` | `ok`·`denied`·`error` | 업무 변경은 `ok`, 보안 기록은 `denied` |
| `chain`·`chain_seq`·`prev_hash`·`row_hash` | | 「해시 사슬」. 사슬이 꺼져 있으면 `""`·null·`""`·`""` |

`changes`·`meta` 값은 JSON 의 null·참거짓·정수·문자열·배열·객체만 쓴다. 실수·Decimal·UUID 는 문자열,
날짜·시각은 ISO 8601 문자열로 바꿔 저장한다(언어마다 실수 표기가 달라 해시가 갈리지 않게).

### 문자열의 NUL

PostgreSQL 의 `text`·`jsonb` 는 NUL(`U+0000`)을 저장하지 못한다(`DataError`). 감사 쓰기는 **한 곳**(행을 쓰는 함수 하나
— Django 구현은 `audit.record.save`)에서, 쓰기 직전에 행의 **모든 문자열 값**(위 표의 문자열 칸, `changes`·`meta` 의 키·값,
중첩 배열·객체 포함)의 NUL 을 표지 `\u0000`(역슬래시·`u`·`0000`, 6글자)로 바꾼다. `record_change`·`record_security`·
MCP 호출 감사(`mcp.tool.called`, 대체 훅 실패로 남기는 행 포함)와 `kit_error_answered`·`kit_worker_denied` 받는 쪽·
알림 웹훅·가져오기 등 감사에 쓰는 모든 입구가 이 쓰기를 지난다. 그래서 사용자가 보낸 값에 NUL 이 있어도 감사 행은 빠지지
않고 응답은 500 이 되지 않는다. 해시 사슬은 **바꾼 뒤**의 값으로 계산한다(`kit_audit_verify` 가 같은 값을 읽는다). NUL 이 없는
값은 그대로다. 객체의 키는 바꾼 뒤 같은 키가 둘이 되면(NUL 이 든 `"x<NUL>"` 과 글자 그대로 `"x\u0000"`) 앞에서부터 차례로 뒤의 것에 `#2`·`#3`… 을 붙여 **둘 다 남긴다**(이미 있는 이름이면 다음 숫자). 저장된 뒤에는 진짜 NUL 이 있던 값과 글자 그대로 `\u0000` 이던 값을 구별할 수 없다 — 감사는 사람이 읽는 기록이지 입력의 복원본이 아니다. 벡터: `vectors/audit/nul-replace.json`(치환 규칙)·`vectors/audit/hash-chain.json` 의 `row_with_replaced_nul`(바꾼 값의 해시). 도구 인자 자체는 거부하지 않는다 — 받을지는 앱 도구가 정한다. 승인 큐 제안의 `payload` 처럼 값을 **그대로
실행하는** 저장소는 바꿔 두지 않고 거부한다(ai.md 「제안」).

### AuditChainHead

| 필드 | 규칙 |
|---|---|
| `chain` | 사슬 이름(기본 키) |
| `last_seq` | 마지막 행의 `chain_seq`(빈 사슬 0) |
| `last_hash` | 마지막 행의 `row_hash`(빈 사슬은 시작 해시) |
| `anchor_seq` | 보관 기간 파기가 지운 마지막 칸 번호(지운 적 없으면 0) |
| `anchor_hash` | 그 행의 `row_hash`(지운 적 없으면 시작 해시). 남은 첫 행의 `prev_hash` 다 |

## 감사 문맥

누가·어느 요청·어디서를 기록에 붙인다.

- 요청: `AuditMiddleware` 가 연다. `request_id` 는 들어온 `X-Request-ID` 가 `[A-Za-z0-9._-]{1,64}` 이면 그것, 아니면 새 ULID. 응답 헤더 `X-Request-ID` 로 돌려준다. 주체는 테넌트 미들웨어가 정한 요청 주체를 **쓸 때** 읽는다.
- 요청 밖(작업·MCP·가져오기·AI): `with audit_context(principal, request_id=…, ip=…):`. 출처는 그 주체의 `via` 다. `ip` 는 **줄이기 전** 주소이고 `IP_STORAGE` 가 여기서도 같게 적용된다. 바깥 문맥의 `request_id`·`ip` 를 잇는 곳(가져오기·MCP)은 `inherit=<바깥 문맥>` — 이미 줄어든 값이라 다시 줄이지 않는다(해시를 두 번 하면 같은 요청의 행이 서로 다른 값이 된다).
- `audit_context(…, meta={…})` 의 `meta` 는 그 문맥의 모든 기록 `meta` 에 더해진다(기록 자체의 `meta` 가 이긴다). 가져오기 확정은 요청 안에서 주체를 `via=import` 로 바꾸고 `meta.import_job` 을 단다(sheets.md).

## 요청 IP

감사는 추가만 하므로(UPDATE 없음) 탈퇴·삭제 요청 때 IP 를 나중에 골라 지울 수 없다. 그래서 **저장하는 순간**에 줄인다 — 요청 문맥을 만들 때 한 곳에서 적용해 `AuditContext.ip` 에 이미 줄어든 값이 들어가고, `record_change`·`record_security`(별도 연결)·MCP·가져오기는 그 값을 그대로 쓴다.

**읽기 — `TRUSTED_PROXIES`** (CIDR 목록, 기본 비어 있음)

| 상황 | 쓰는 주소 |
|---|---|
| 목록이 비었다 | `REMOTE_ADDR`. `X-Forwarded-For` 는 믿지 않는다(지금 동작) |
| `REMOTE_ADDR` 가 목록 밖이다 | `REMOTE_ADDR`. 헤더는 무시 |
| 목록 안이다 | `X-Forwarded-For` 를 **오른쪽부터** 읽어 신뢰 프록시를 건너뛴 첫 주소. 왼쪽 값은 클라이언트가 위조할 수 있어 그 오른쪽에서 멈춘다 |
| 읽는 중 빈 값·주소가 아닌 값·포트나 영역(`%`)이 붙은 값을 만났다 | 헤더 전체를 버리고 `REMOTE_ADDR` |
| 헤더가 없거나 모두 신뢰 프록시다 | `REMOTE_ADDR` |

IPv4 매핑 IPv6(`::ffff:a.b.c.d`)는 IPv4 로 본다 — 주소뿐 아니라 `TRUSTED_PROXIES` 의 망도 같다(`::ffff:a.b.c.d/n` 은 `a.b.c.d/(n-96)`). 그래서 같은 peer 를 IPv4·매핑 IPv6 어느 쪽으로 받든, 목록을 어느 쪽 표기로 적든 같은 클라이언트를 고른다. 접두가 96 보다 짧은 매핑 CIDR 는 IPv4 망으로 옮길 수 없어 기동 때 `kit_audit.E002` 로 거부한다. 쓰는 주소는 정규 표기(소문자·`::` 압축)다. 항목이 CIDR 이 아니면 기동 때 `kit_audit.E002`(목록이 아니어도 같다) — 검사를 건너뛰고 런타임에 와도 그 항목은 믿지 않는다.

**저장 — `IP_STORAGE`** (기본 `raw`, 지금 동작)

| 값 | 저장 |
|---|---|
| `raw` | 주소 그대로 |
| `truncate` | IPv4 마지막 8비트(/24)·IPv6 뒤 80비트(/48)를 0으로: `198.51.100.0`·`2001:db8:1234::`. 주소로 읽을 수 없으면 `""` |
| `hash` | `HMAC-SHA256(key = SHA-256("sandcorp-kit:audit:ip:" + SECRET_KEY), 정규 표기)` 16진의 **앞 32자**(`ip` 칸 45자에 맞춘다). 같은 주소는 같은 값. 새 비밀을 두지 않는다 |
| `omit` | `""` |

빈 주소는 모든 형식에서 `""`(요청 밖 문맥은 IP 가 없다). 모르는 값은 기동 때 `kit_audit.E001` — 런타임에 와도 `omit` 처럼 닫힌다.

**`AUDIT` 절 형식** — `AUDIT` 키가 없으면 기본값(`raw`·프록시 없음)이다. 키가 있는데 dict 가 아니면(목록·문자열 등) 설정 오류이고 기본값으로 읽지 않는다: 기동 때 `kit_audit.E003`, 검사를 건너뛴 런타임에서는 저장 `omit`·신뢰 프록시 없음으로 닫힌다(원문 IP 를 남기지 않는다).

## 두 저장 경로

| 경로 | 쓰는 곳 | 롤백 |
|---|---|---|
| ① 업무 변경 `record_change` (`track` 이 부름) | 업무와 **같은 연결·트랜잭션** | 업무가 롤백되면 같이 없다 |
| ② 보안 기록 `record_security`·`deny` | 쓰기마다 새로 여는 **별도 DB 연결**(autocommit), 쓰고 바로 닫는다 | 업무가 롤백돼도 남는다 |

- 보안 기록 대상: 권한(스코프) 거부, `tenant_mismatch`·`tenant_forbidden`, (뒤 티켓) 인증 실패·확인 토큰 거부·원문 열람 거부.
- 같은 감사 문맥(요청) 안의 같은 `(action, reason)` 은 1건이다. 서비스가 `deny` 로 남긴 거부가 응답 때 다시 남지 않는다.
- 업무 트랜잭션은 아직 커밋되지 않은 테넌트를 만들었을 수 있으므로 `tenant` 에 DB FK 제약을 걸지 않는다(별도 연결이 그 행을 기다리면 같은 스레드에서 교착).
- SQLite 는 다른 연결이 쓰는 동안 잠기므로 같은 연결에 쓴다 — 롤백되면 같이 없다. SQLite 는 시험 전용이다.
- 시험(PostgreSQL·MySQL): 시험 트랜잭션을 롤백해도 보안 기록은 남는다. `django/conftest.py` 가 다음 시험 전에 지운다(`forget_committed_security_log`).

Django:

```python
from sandcorp_kit.audit.security import deny

if "booking.confirm" not in principal.scopes:
    raise deny("booking.confirm", target=booking)   # 기록하고 403 insufficient_scope 를 돌려준다
# 다른 오류로 거부할 때: raise refuse(error, action, reason) — 기록하고 error 를 돌려준다(perm 보호 규칙)
```

코어 미들웨어가 `KitError` 를 응답으로 바꿀 때 신호 `kit_error_answered` 를 보내고, 감사가 `security = True`
인 오류(`insufficient_scope`·`tenant_mismatch`·`tenant_forbidden`)를 `reason` = 오류 코드로 남긴다.

## 추적

```python
track(Booking, fields=["course", "student", "status", "memo"], exclude=[], label="booking")
```

- 앱 `ready()` 에서 부른다. **기본 거부** — `fields` 로 선언한 열만 남긴다. 모델에 열을 더해도 `fields` 에 넣기 전에는 기록되지 않는다.
- `fields` 가 없거나 비면 시작 오류(`ImproperlyConfigured`). 조용히 전부 남기지도, 아무것도 안 남기지도 않는다.
- `exclude` 는 선언한 `fields` 안에서만 뺀다. 선언하지 않은 이름을 주면 시작 오류. `exclude` 가 `fields` 를 모두 덮어 남는 열이 0개여도 시작 오류(`ImproperlyConfigured`).
- label 기본은 모델 이름 소문자, 두 모델이 같은 label 을 쓰면 설정 오류.
- 저장 직전에 DB 에서 이전 값을 한 번 읽어(질의 1회) 바뀐 필드만 남긴다. `update_fields` 가 있으면 그 필드만 본다. 바뀐 것이 없으면 행을 쓰지 않는다.
- FK 는 대상 pk 를 값으로 쓴다(키는 필드 이름 `course`).
- 대량 `update()`·`bulk_*` 는 신호가 없다 — 서비스 함수가 `record_change(action, target_type=, target_id=, changes=)` 로 남긴다. `tenant_id` 를 주지 않으면 문맥 테넌트이고, 테넌트에 속하지 않는 전역 행의 변경은 `global_row=True` 로 문맥 테넌트에 들어가지 않게 한다.
- 바깥 트랜잭션 없이 저장하면 업무 저장과 감사 쓰기가 각각 커밋된다. 서비스 함수는 `transaction.atomic()` 안에서 고친다.

## 조회

`history(obj, scopes)` 와 HTTP `GET /kit/audit/<type>/<id>/` → 타임라인(오래된 것부터, `at`·`id` 순).

```json
{"items": [{"at": "2026-12-01T00:00:00.000000Z",
            "actor": {"sub": "7", "kind": "user", "display": "teacher"},
            "via": "web", "action": "booking.updated",
            "changes": {"memo": ["", "창가 자리"]}, "ai_draft": null}]}
```

- 항목마다 표시값을 함께 준다: `action_label`(`예약 수정` 꼴), `labels`(필드 → verbose_name), `shown`(필드 → `[이전, 이후]` 표시값 — 선택지 라벨, FK 는 아래 「FK 표시값」, 빈 값은 null, 시각은 ISO 그대로). 원래 값 `changes` 는 그대로 남는다. AI 실행 주체는 `actor.display` 가 「AI」(제안 번호는 `sub`).
- FK 표시값: 대상 모델이 클래스 속성 `kit_display = "<필드 이름>"` 로 표시 필드를 선언하고, 보는 주체가 그 필드를 읽을 수 있으면(`read_scope` 보유, `secret` 아님) 지금 그 필드 값 — 필드가 개인정보(`pii`)면 목록·상세와 같은 마스킹을 거친 값(원문은 이력에 나오지 않는다). 선언이 없거나, 읽을 수 없거나, 대상이 없거나 값이 비면 pk 문자열. `__str__` 은 쓰지 않는다(보호 필드를 돌려줄 수 있다).
- 문맥 테넌트의 `kind=change` 행만. 다른 테넌트 객체는 빈 목록(존재를 드러내지 않는다).
- 보는 주체가 읽을 수 없는 필드(`read_scope` 미보유)는 `changes` 에서 키째 빠진다. `secret` 은 저장 때 이미 `***`.
- `<type>` 이 `track` label 이 아니면 404 `not_found`, 로그인이 없으면 401 `unauthenticated`, `audit.read` 스코프가 없으면 403 `insufficient_scope`(보안 기록).
- Django(extra `ninja`): `api.add_router("kit/audit/", router(<요청 → Principal>))`(`sandcorp_kit.audit.http`, core.md 「HTTP(django-ninja)」) — 주체 함수는 스코프를 채운 주체를 낸다.

## 해시 사슬

`HASH_CHAIN` 을 켜면 행마다 앞 행의 해시를 잇는다(전자서명 증적 K29·접속기록 K30 이 쓴다).

- **사슬 이름** `chain` = `<kind>:<tenant id>`, 테넌트가 없으면 `<kind>:-`. 업무 변경과 보안 기록은 다른 사슬이다(서로 다른 연결로 쓰므로).
- **칸 번호** `chain_seq` 는 사슬 안에서 1부터 1씩.
- **시작 해시**는 `0` 64개. 첫 행의 `prev_hash` 다.
- **해시 입력**은 아래 19개 키를 가진 JSON 객체다(`row_hash` 는 넣지 않는다):
  `id`, `chain`, `chain_seq`(정수), `kind`, `tenant`(id 문자열 또는 null), `at`, `actor_sub`, `actor_kind`,
  `actor_display`, `via`, `action`, `target_type`, `target_id`, `changes`, `meta`, `request_id`, `ip`, `result`, `prev_hash`.
- **`at` 표기**: UTC, `YYYY-MM-DDTHH:MM:SS.ffffffZ`(마이크로초 6자리 고정).
- **정규 JSON**: 객체 키를 유니코드 코드 포인트 순으로(안쪽 객체도), 구분자 `,`·`:` 뒤 공백 없음, 비 ASCII 문자는 그대로(이스케이프하지 않음).
  문자열 이스케이프는 `"`→`\"`, `\`→`\\`, U+0008·0009·000A·000C·000D → `\b`·`\t`·`\n`·`\f`·`\r`, 나머지 U+0000–001F → `\u00XX`(소문자 16진).
  `/` 는 이스케이프하지 않는다. 정수는 10진, 앞 0 없음.
- **`row_hash`** = 정규 JSON 의 UTF-8 바이트의 SHA-256, 소문자 16진 64자.
- **붙이기**: `AuditChainHead` 행을 잠그고(`SELECT … FOR UPDATE`) `chain_seq = last_seq + 1`, `prev_hash = last_hash` 로 행을 넣고 머리를 고친다. 잠금은 트랜잭션 끝까지라 같은 사슬(= 같은 테넌트·kind)의 쓰기는 한 줄로 선다. 머리가 있는 사슬에 붙이는 데 드는 질의는 잠그고 읽기·행 넣기·머리 고치기 셋이다(MySQL 은 아래 존재 확인이 하나 더). 머리가 없으면 먼저 넣은 뒤 잠근다. MySQL 은 없는 키를 잠그는 읽기가 틈 잠금이라 다른 연결(보안 기록)의 머리 만들기를 막으므로 먼저 잠그지 않고 있는지 본다. PostgreSQL·SQLite 는 틈 잠금이 없어 곧바로 잠그고 읽고, 없을 때만 넣은 뒤 다시 잠근다(동시에 처음 쓰는 둘은 한쪽의 넣기가 `IntegrityError` 로 지고 둘 다 같은 머리를 잠근다).
- 사슬이 꺼져 있을 때 쓴 행은 사슬에 들지 않는다. 나중에 켜면 그때부터 1번이다.

### 끊김 검사

`manage.py kit_audit_verify [--chain <이름>] [--database <별칭>]` — 사슬마다 한 줄.

```
ok change:01JB… 4
BROKEN change:01JC… #2: 칸 번호가 3 — 앞 행이 빠졌다
```

| 끊김 | 판단 |
|---|---|
| 앞 행이 빠졌다 | `chain_seq` 가 `anchor_seq` 다음부터 1씩 이어지지 않는다 |
| 이음이 틀렸다 | `prev_hash` 가 앞 행의 `row_hash`(남은 첫 행은 `anchor_hash`)와 다르다 |
| 행이 바뀌었다 | 다시 계산한 `row_hash` 가 저장된 값과 다르다 |
| 끝 행이 빠졌다 | 머리의 `last_seq`·`last_hash` 가 마지막 행과 다르다, 또는 머리가 없다 |

끊긴 사슬이 하나라도 있으면 종료 코드 1. 사슬 전체를 처음부터 다시 계산해 바꿔 쓴 위조는 이 검사로 알 수 없다 —
바깥에 머리 해시를 남기는 것(K29 증적)이 그 몫이다. 검사하는 사이 보관 기간 파기가 닻을 옮긴 사슬은 새 닻부터 다시
본다(끊김으로 치지 않는다).

## 보관 기간

`AUDIT.RETENTION` = `"365d"`(일)·`"18m"`(30일씩)·`"2y"`(365일씩). 없거나 `None` 이면 **아무것도 지우지 않는다**(질의도
하지 않는다). 하한은 1일이고, 꼴이 틀리거나 0·1000년 초과면 설정 오류(`kit_audit.E004`, 런타임에서는 `KitConfigError`)다.
법정 최소 기간은 앱마다 달라 키트가 정하지 않는다.

`at < 지금 − 보관 기간` 인 업무 변경·보안 기록을 지운다. 테넌트 문맥 없이 모든 행을 보므로 테넌트가 없는 행과 이미
지워진 테넌트의 행도 지운다.

| 행 | 지우는 법 |
|---|---|
| 사슬에 든 행(`chain` 있음) | 지금 `HASH_CHAIN` 값과 무관하게 사슬마다 닻 다음부터 **앞쪽만** 지우고 `anchor_seq`·`anchor_hash` 를 옮긴다. 기간 안의 행을 만나면 거기서 멈춘다(`at` 순서가 칸 순서와 어긋난 행은 다음 날 지워진다) |
| 사슬에 들지 않은 행(`chain` = `""`) | 시각으로 지운다 |

- **끊긴 사슬**: 앞에서부터 지우다 칸 번호·`prev_hash`·`row_hash` 가 맞지 않는 행을 만나면 그 행부터는 지우지 않는다
  (지우면 `kit_audit_verify` 가 찾을 흔적이 없어진다). 로그 `sandcorp_kit.audit` ERROR 를 남기고, 다른 사슬은 계속 지운다.
- **트랜잭션**: 한 트랜잭션은 1000행까지다. 사슬 묶음은 사슬 머리를 잠가 붙이기와 줄을 서고, 잠금은 그 묶음의 커밋까지다.
  중간에 멈추면 커밋한 묶음은 지워진 채로 남고 다음 실행이 이어서 지운다. 바깥 트랜잭션 안에서 부르면 `RuntimeError`.
- **주기 작업** `audit.events.purge` — 매일 03:50, 전역(`scope="global"`), 놓친 회차는 한 번. `sandcorp_kit.jobs` 를 설치한
  앱에서 `kit_worker` 가 돌린다. 회차 결과 `purged=<행> broken=<끊긴 사슬 수>`.
- **관리 명령** `manage.py kit_audit_purge [--database <별칭>]` — `kit_jobs` 를 쓰지 않는 앱이 cron 에서 부른다.
  `purged=<행>` 을 적고, 끊긴 사슬이 있으면 `BROKEN` 줄과 종료 코드 1.
- **함수** `sandcorp_kit.audit.retention.purge_expired(at=None, *, using="default", batch=1000)` → `Purged(removed, broken)`.
- 지워진 행은 타임라인(「조회」)에도 없다. 감사 기록을 증거로 읽는 기능(전자서명 검증, documents.md)은 그 증거를 남겨야
  하는 기간보다 보관 기간을 길게 둔다.
- 백업·복제본에 남은 행은 이 파기가 지우지 않는다.

## 시스템 검사

| code | 조건 |
|---|---|
| `kit_audit.E001` | `IP_STORAGE` 가 모르는 값 |
| `kit_audit.E002` | `TRUSTED_PROXIES` 가 CIDR 목록이 아니다 |
| `kit_audit.E003` | `AUDIT` 이 dict 가 아니다 |
| `kit_audit.E004` | `RETENTION` 의 꼴이 틀리다 |

## 데모

- `PATCH /api/bookings/<id>` `{"memo"?, "status"?}` — 한 트랜잭션. `status=confirmed` 는 `booking.confirm` 스코프(perm 역할, spec/modules/perm.md 「데모」)가 필요하고, 없으면 403 `insufficient_scope` · 같이 보낸 메모도 롤백 · 보안 기록 1건.
- `GET /kit/audit/booking/<id>/` 타임라인. 예약·학생을 추적하고(학생 `access_code_hash` 는 `***`, `phone` 은 `student.read_contact` 가 있을 때만 보인다), `HASH_CHAIN` 을 켠다.
