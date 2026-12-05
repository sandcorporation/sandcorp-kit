# privacy — 개인정보 노출 통제 (M13 앞부분, `kit_privacy`)

필드에 `pii` 를 표시하면 목록·MCP·엑셀·감사·로그·AI 입력에서 **기본 마스킹**하고, 원문은 `privacy.reveal` 스코프와 `reveal()` 을 거쳐서만 나간다. 열람·다운로드는 모두 접속기록(`AccessLog`)에 남는다. HTTP 규약: [`openapi/privacy.yaml`](../openapi/privacy.yaml). 이 문서는 노출 통제(마스킹·해제·접속기록·점검)다 — 암호화·보관 파기는 이어지는 절(#31)에서 더한다.

## 표시와 훅

필드에 `FieldRule(pii=<종류>)` — 종류는 `name`·`phone`·`email`·`address`·`birth`·`account`·`rrn`·`text`(자유 서술 — 통째로 `***`). `read_scope`·`secret` 과 함께 둘 수 있다(`secret` 과는 시스템 점검 오류 `kit_privacy.E003` — 어떤 출력에도 나가지 않는 필드에 표시가 필요 없다). 읽기 스코프(M0 「필드 공개」)가 먼저 걸리고, 읽을 수 있는 필드만 마스킹이 걸린다.

코어는 `PiiPolicy`(`mask`·`scrub_input`·`is_masked`·`on_read`·`on_export`)만 알고, 앱 `kit_privacy` 가 `ready()` 에서 한 번(여러 번 불러도 같은 정책) 설치한다. **privacy 를 설치하지 않으면 표시는 아무 일도 하지 않고** M0 필드 공개 규칙만 돈다(벡터 `core/list-query.json`·`mcp/2025-11-25/model-tools-fields.json` 은 정책 없이 도는 쪽을 고정한다).

| 자리 | 동작 |
|---|---|
| `ListSpec` 목록·집계 | 표시 필드 값을 마스킹. `group_by` 로 개인정보 필드를 묶으면 키도 마스킹. 마스킹한 줄 수만큼 접속기록 `view`(대상 모델·건수·필드 이름, 원문 없음) |
| MCP keyset(`run_keyset`) | 출력은 마스킹. 커서는 서명만 한 것(암호화 아님)이라 개인정보 필드를 **정렬 키로 못 쓴다**(`invalid_filter`, `fields.sort`) |
| MCP 도구 한 건·수정 미리보기 | 목록과 같은 마스킹(`from` 값도) |
| 엑셀·CSV 내보내기 | 마스킹이 기본. [내보내기](#내보내기·다운로드·가져오기) 참고 |
| 감사 행 | 변경 전·후 값에 마스킹한 값만 저장 — 감사에 원문이 없다 |
| 로그 | `RedactSecrets` 가 `secret` 이름은 `***`, 개인정보 필드 이름의 값은 종류 규칙으로 마스킹. `name` 종류도 키 이름(`name`)으로 가린다 — 키가 흔해 개인정보 아닌 `name` 값도 가려지는 것은 받아들이고, 개인정보 아닌 이름은 `title`·`label` 같은 다른 키로 남긴다 |
| AI 입력 | `ai.run` 이 변수를 `scrub_input` 으로 거른 사본으로 렌더한다 — 표시된 필드 이름의 키는 종류 규칙으로, 나머지 글 속 주민번호·전화·메일 꼴은 `scrub_text`. 모델 호출·`input_text` 저장에 원문이 없다 |

알려진 한계: 개인정보 필드의 **검색·필터·정렬**은 마스킹과 별개로 열려 있다(읽기 스코프만 걸림) — 값을 짐작해 맞혀 보는 길을 막으려면 블라인드 인덱스(#31)로 정확 일치만 두거나 스코프를 건다.

## 마스킹

벡터 [`vectors/privacy/masking.json`](../vectors/privacy/masking.json)이 고정한다(`mask`·`scrub_text`·`looks_masked`). 값이 비어 있으면(`None`·`""`) 그대로 둔다. 확장 지점 `masking.set_rule(kind, rule)`(앱 `ready()` 에서 한 번).

| 종류 | 규칙 | 예 |
|---|---|---|
| `name` | 첫·끝 글자만, 둘이면 앞만, 하나면 `*` | `홍길동` → `홍*동`, `홍길` → `홍*` |
| `phone` | M0.2 ⑥ `PhoneNumber.masked`(가운데). 읽히지 않는 옛 값은 끝 4자리만 | `010-****-5678`, `옛 값 0000` → `****0000` |
| `email` | 앞 두 글자(짧으면 한 글자·없음) + `***@도메인`. `@` 가 없으면 `***` | `ho***@example.com` |
| `address` | 동·읍·면·리·로·길·가 마디까지, 나머지 `***`. 단위가 없으면 앞 두 마디. 두 마디 이하는 `***` | `서울특별시 강남구 역삼동 ***` |
| `birth` | 연도만(여덟 자리 이상), 짧은 꼴은 앞 두 자리 | `1990-**-**` |
| `account` | 뒤 4자리만, 네 자리 이하는 모두 가림 | `***-***-**6789` |
| `rrn` | 생년월일 6자리만 | `900101-*******` |
| `text` | 자유 서술(문의 본문 등) — 통째로 가림, 길이도 드러내지 않는다 | `***` |

## 해제 — `reveal`

`privacy.reveal(principal, obj, fields, reason="")` 는 원문을 내보내는 **유일한 길**이다.

1. `privacy.reveal` 스코프(`require`, 객체 규칙·테넌트 확인 포함) — 없으면 403 `insufficient_scope`, 아무 기록도 남기지 않고 막힌다.
2. `fields` 는 비어 있지 않고, 모두 `pii` 표시가 있고 주체가 읽을 수 있는(`read_scope`) 필드. 아니면 400 `invalid_args`(`fields[이름]=["not_pii"]`) — 읽을 수 없는 필드는 있는지도 알리지 않는다.
3. `rrn` 은 늘 사유가 필요하다. 그 밖은 `PRIVACY.REQUIRE_REVEAL_REASON`(기본 끔)이 켜졌을 때만. 사유 없음 → 400 `invalid_args`(`reason` `required`).
4. 한 트랜잭션에서 `AccessLog(action=reveal, target, reason, detail={fields})` + 감사 `privacy.revealed`(meta: 필드 이름·접속기록 id, 원문 없음) + 사건 `privacy.data.revealed` 를 쓰고 원문을 돌려준다.

데모: `GET /api/students/{id}` 는 마스킹, `?reveal=name,phone&reason=…` 는 위 길.

## 접속기록 — `AccessLog`

감사와 별도 표(`kit_privacy_access_log`), 테넌트마다 **추가만** 한다.

| 열 | 내용 |
|---|---|
| `at`·`user_id`·`actor_kind`·`actor_display`·`ip`·`request_id` | 계정·접속 일시·접속지(감사 문맥의 IP)·요청 번호 |
| `action` | `view`·`reveal`·`update`·`delete`·`download`·`import`·`export` |
| `target_type`·`target_id` | 처리한 정보주체의 식별 정보 — 모델 이름과 내부 기본 키. 목록·내보내기는 `target_id` 가 비고 `count` 로 건수를 낸다 |
| `count`·`reason`(500자)·`detail` | 건수, 다운로드·내보내기·원문 열람의 사유, 필드 이름 등(원문 없음) |
| `chain_seq`·`prev_hash`·`row_hash` | 테넌트마다 한 줄 해시 사슬 |

- **원문 없음**: 어떤 열에도 개인정보 원문을 넣지 않는다. `repr`·`str` 에는 사유·상세도 싣지 않는다.
- **NUL**: 사유·대상·세부의 NUL(`\x00`)은 해시를 내기 전에 `\u0000`(6글자)로 바꿔 쓴다 — PostgreSQL `text`·`jsonb` 가 저장하지 못한다. 감사 기록(`audit.record.save`)과 같은 치환이고, 저장하는 값과 해시가 같다.
- **마스킹한 상세도 조회**: 마스킹한 개인정보를 내보내는 입구(목록·상세·MCP·내보내기)는 모두 조회 한 줄을 남긴다. 단건 상세는 `PiiPolicy.on_read(principal, model, fields, 1, target_id=<기본 키>)` 로 목록(`ListSpec.present`)과 같은 길이고 `target_id` 가 실린다(목록은 비운다).
- **추가만**: 저장된 행을 다시 `save`·`delete` 하거나 질의 집합의 `update`·`delete`·`bulk_update`·`update_or_create` 를 부르면 `AccessLogImmutable`(코드 오류, HTTP 로 나가지 않는다).
- **해시 사슬**: 감사의 `HASH_CHAIN` 설정과 무관하게 **늘** 켜져 있다. 입력은 감사와 같은 정규 JSON(`audit.chain.canonical`) + 열 목록 `id·tenant·at·user_id·actor_kind·actor_display·ip·action·target_type·target_id·count·reason·detail·request_id·chain_seq·prev_hash`. 쓰기는 사슬 머리(`AccessChainHead`, 키 `access:<테넌트>`)를 잠가 줄을 세운다.
- **검증**: `access.verify()` / `kit_privacy verify` — 닻부터 끝까지 칸 번호·`prev_hash`·`row_hash`·머리의 끝 행을 본다. 고친 행·중간·끝 행 삭제를 찾는다.
- **보관**: `PRIVACY.ACCESS_LOG_RETENTION`(`"365d"`·`"18m"`·`"2y"`, 기본 `1y`). **1년 미만은 설정 오류**(`kit_privacy.E001`, 5만 명 이상 처리·고유식별정보·민감정보 시스템은 2년 이상 — 안전성 확보조치 기준 제8조①, 납품 전 고시 원문 재확인). 기간이 지난 **앞쪽** 행만 `purge_expired()`(주기 작업 `privacy.access_log.purge`, 매일 03:20, 테넌트마다 / `kit_privacy purge-access-log`)가 지우고 사슬 닻(`anchor_seq`·`anchor_hash`)을 옮긴다 — 검증은 닻부터 시작한다. 기간 안의 행이 끼어 있으면 거기서 멈춘다. 이 함수 밖에는 지우는 길이 없다.

## 내보내기·다운로드·가져오기

개인정보 열이 들어 있는 입구는 **나가기 전에** 사유·권한을 확인하고 접속기록을 남긴다(막히면 아무 것도 나가지 않는다).

| 입구 | 동작 |
|---|---|
| 내보내기(`export_response`) | 쿼리 `reason`, `reveal=1`(또는 `true`)을 뗀 뒤 목록 쿼리로 본다. 개인정보 열이 보이면: 마스킹이 기본 + 사유 필수(`PRIVACY.REQUIRE_REASON`, 기본 켬 — 400 `invalid_args` `reason` `required`). `reveal=1` 은 `privacy.reveal` 스코프(403) + 사유(필수)가 있어야 원문. 접속기록 `export`(건수·사유·`detail.fields`·`detail.reveal`) |
| 오류 파일 내려받기 | 원문이 아니라 마스킹한 열만 담고, 접속기록 `download`(사유는 묻지 않는다) |
| 가져오기 확정 | 접속기록 `import`(건수) |
| 가져오기 검증 | 개인정보 열에 `*` 가 든 값 = 마스킹한 값을 되올린 것 → 줄 오류 `masked_value`("마스킹된 값이다"). 내려받은 마스킹 파일을 그대로 올려 원문을 덮어쓰지 못한다. 저장되는 줄 오류의 `value`(올린 칸 값)도 개인정보 열이면 마스킹해 둔다(작업 JSON·DB 에 원문이 없다) |

## 점검 — `kit_privacy access-review`

`review(since, until)`(기본 지난 30일, 반열린 구간) — 기록 수·`action` 별 건수·표시된 줄·사슬 검증. 표시: `bulk`(`view`·`download`·`export`·`reveal` 의 `count ≥ PRIVACY.REVIEW_BULK`, 기본 1000), `off_hours`(`PRIVACY.OFFICE_HOURS` 기본 `"09:00-18:00"` 밖이거나 주말, 시간대는 Django `TIME_ZONE`). 점검 주기는 고객 내부관리계획이 정한다(2025-10 개정으로 「월 1회」가 내부관리계획 사항, 납품 전 고시 원문 재확인). 명령은 `--since`·`--until`(`YYYY-MM-DD`)·`--json`·`--tenant`, 사슬이 끊겼으면 종료 코드 1.

## HTTP — `privacy.http.router(<요청 → 주체>)`

`api.add_router("kit/privacy/", router(principal_of))`(extra `ninja`, `spec/modules/core.md` 「HTTP(django-ninja)」). 권한을 질의 검증보다 먼저 본다.

| 길 | 스코프 | 뜻 |
|---|---|---|
| `GET access-log` | `privacy.read` | 접속기록 목록(최신순). `action`·`since`·`until`·`page`, 모르는 인자·틀린 값은 400 `invalid_filter` |
| `GET access-review` | `privacy.read` | 점검 보고서(위 `Review`). `since`·`until` |

수정·삭제 길은 없다. 테넌트는 요청 문맥 — 다른 테넌트의 기록은 보이지 않는다.

## 암호화 — `EncryptedField`·`BlindIndexField` (M13)

주민번호·보호자 연락처·웹훅 비밀처럼 DB 에서도 읽히면 안 되는 열은 `EncryptedField`(텍스트 열) 로 선언한다. 저장값은 봉인한 문자열이다.

- 값 모양 `enc1:<kid>:<base64url(nonce 12바이트 ‖ 암호문 ‖ 태그 16바이트)>` — AES-256-GCM. 연관 데이터(AAD)는 소문자 `<앱 라벨>.<모델>.<필드>` 라서 암호문을 다른 열로 옮기면 열리지 않는다. 봉인마다 새 nonce. 벡터: `vectors/privacy/encrypted-field.json`(nonce 를 고정한 봉인·열기).
- **앱이 저장하는 문자열은 접두어와 무관하게 늘 평문으로 봉인한다**(`enc1:…` 꼴의 글도 평문 — 암호문으로 오인해 풀지 않는다). 이미 봉인된 값은 `Unreadable` 표지로만 가린다. 반대로 **DB·직렬화 파일에서 읽는 값**은 `enc1:` 로 시작하면 봉투로 본다 — 형식이 손상돼도(`enc1:old:AAAA!AAAA`) 평문이 아니라 복호 실패(`Unreadable`·원본 보존, `rotate` 는 실패로 세고 그대로 둠, `reveal` 은 `NeedsHuman`)이고 `status` 는 `by_kid["(corrupt)"]` 로 센다. 복호 오류 메시지·로그는 형식을 검증한 키 id 만 싣는다(`is_sealed` = 접두어·키 id 형식·base64url 몸통을 모두 갖춘 값).
- 봉인 전의 옛 평문(봉인된 값의 모양이 아닌 값)은 그대로 읽힌다 — `kit_privacy rotate` 가 봉인한다. 빈 문자열은 봉인하지 않는다.
- 키 묶음은 환경 변수(또는 `SANDCORP_KIT["CRYPTO"]` 의 `KEYS`·`RECOVERY_KEYS`·`INDEX_KEY`). 키는 base64url 로 쓴 32바이트, 키 id 는 `[a-z0-9][a-z0-9_-]{0,31}`.

| 환경 변수 | 뜻 |
|---|---|
| `KIT_ENCRYPTION_KEYS` | 운영 묶음 `kid:키,kid:키…` — **첫 키가 쓰기 키**, 나머지는 읽기만 |
| `KIT_BLIND_INDEX_KEY` | 블라인드 인덱스 키 `id:키` — 암호화 키와 별개 |
| `KIT_RECOVERY_KEYS` | 복구 묶음 — 운영 환경 밖에 보관하다 백업 복원 때만 일시 적재. 운영 묶음과 id 가 겹치면 설정 오류 |

- 키가 없으면 `DEMO_MODE`·`ALLOW_FAKE`·`TESTING` 에서만 개발 키(`dev`)를 쓰고 그 밖에서는 설정 오류. 오류·`repr`·로그에는 키 id 만 나간다 — 키·평문은 나가지 않는다.
- `cryptography` 는 extras `privacy`. 처음 봉인·열기 할 때 import 한다 — 없으면 501 `feature_unavailable`. extras 없는 설치에서도 앱은 켜진다.
- 고객 KMS 는 `set_key_provider` 확장 지점(키 묶음을 돌려주는 함수).
- 블라인드 인덱스 `BlindIndexField(source, normalizer=…)` 는 짝 열 하나 — `<인덱스 키 id>:<HMAC-SHA256 hex>`. 정규화 `digits`(숫자만)·`lower`·`none`. 검색은 `blind_q(Model, "열", 값)`. 봉인한 열에는 `exact` 도 못 걸고(`FieldError`) 순서·부분 일치도 없다.
- 목록 정의(`ListSpec`)는 봉인한 열을 **정렬·묶기·`exact` 밖 필터**로 선언하면 `ImproperlyConfigured`. `exact` 는 짝 블라인드 인덱스가 있을 때만 — 요청 값을 같은 정규화로 인덱스에 걸어 찾는다.
- `pii="rrn"` 은 `FieldRule.legal_basis`(법령명·조문)가 있어야 하고(`kit_privacy.E004`) `EncryptedField` 여야 한다(`kit_privacy.E005`).
- `kit_privacy` 는 `serializers`·내보내기에서도 봉인한 문자열을 그대로 싣는다 — 원문은 `reveal` 을 지나야 한다.

### 키 회전·운영 제거·폐기

| 명령 | 하는 일 |
|---|---|
| `kit_privacy keys` | 쓰기 키·묶음·키별 봉인 건수·봉인 안 된 평문 건수·인덱스가 빈 열 |
| `kit_privacy rotate` | 새 키를 묶음 맨 앞에 둔 뒤 옛 키·평문 값을 쓰기 키로 다시 봉인(배치 200, 이어하기). `RotationRun` 에 진행률. 풀 수 없는 값이 있으면 그 행은 건너뛰고(`on_failure` 와 무관) `failed` — 명령은 「건너뜀 N건」을 출력한다. 복구 키를 적재해 다시 돌린다 |
| `kit_privacy retire <kid>` | 그 키로 봉인된 값이 남아 있으면 거부(`409`). 없으면 `retired_at` 을 적는다 — 이제 운영 묶음에서 뺀다 |
| `kit_privacy destroy <kid>` | `retired_at` + `PRIVACY.BACKUP_RETENTION`(기본 `6m`) 전에는 거부 — 그 키로 된 마지막 백업이 사라진 뒤에만 |
| `kit_privacy reindex` | 블라인드 인덱스를 지금의 인덱스 키로 다시 계산(`update()` 로 바꾼 행도 이 길로 맞춘다) |

### 복호 실패 견딤 — `EncryptedField(on_failure="unreadable")`

기본은 `on_failure="raise"`(풀 수 없으면 `DecryptionFailed` — 웹훅 비밀처럼 닫혀야 하는 열, 동작 그대로). `"unreadable"` 이면 풀 수 없는 값(키 없음·태그·AAD 불일치)을 읽을 때 오류 대신 `Unreadable` 값 객체를 돌려준다. 키 운영 제거·백업 복원·키 분실로 한 줄을 못 풀어도 목록 전체가 무너지지 않게 하는 옵션이다.

| 자리 | 동작 |
|---|---|
| 값 객체 | 거짓 값. 원본 암호문(`raw`)을 들고 있다. `repr` 에는 키 id 만, `str()`·`format`·감사 `jsonable` 은 표지 `[unreadable]`, JSON(알림 `vars`)에는 못 들어간다 |
| 읽기(`from_db_value`) | `Unreadable`. 새 값을 대입하면 정상 봉인 |
| 저장(`get_prep_value`) | `Unreadable` 이면 원본 암호문을 그대로 쓴다 — 같은 행을 `save()` 해도 바이트가 그대로 |
| 직렬화(`value_to_string`) | 원본 암호문을 싣는다. 표지는 싣지 않는다 |
| 역직렬화(`to_python`: `loaddata`) | 풀 수 없는 `enc1:` 봉투를 오류 없이 원본 암호문을 든 `Unreadable` 로 받는다 — 키 없는 상태의 `dumpdata`→`loaddata` 가 암호문을 잃지 않고, 키를 복구하면 다시 읽힌다 |
| 짝 `BlindIndexField` | 원본이 `Unreadable` 이면 다시 계산하지 않고 저장값을 둔다(`reindex` 도 건너뜀) |
| 출력(목록 `present`·MCP `run_keyset`·엑셀·집계 키) | 값 자리에 표지 `[unreadable]` 만 — 마스킹 규칙을 타지 않고 원문·암호문이 없다. `looks_masked(표지)` 는 참이라 가져오기가 표지를 값으로 받지 않는다 |
| `reveal` | `NeedsHuman`(500 `needs_human`, 접속기록 없음) — 표지를 원문처럼 내주지 않는다. 키를 복구한 뒤 다시 연다 |
| 폼(admin) | 입력칸은 비어 보이고, 빈 칸 제출은 암호문을 지우지 않는다(`save_form_data`) |
| 운영 로그 | 요청(`TenantMiddleware`)·작업 하나에 한 번 — 열·키 id·행 id 만(20행까지). 요청 밖에서는 보는 즉시 |

열을 `on_failure` 로 바꾸는 마이그레이션은 `AlterField` 이고 DB 모양은 같다.

백업은 재암호화하지 않는다. 복원할 때 복구 키를 일시 적재하고 `rotate` 로 현재 키로 바꾼다. `/readyz` 의 `privacy` 항목은 운영 묶음에 `retire` 한 키가 남았거나(`retired_key_in_use:<kid>`) 복구 묶음에 폐기한 키가 남았으면(`destroyed_key_present:<kid>`) 503.

## 보관 정책·파기 (M13)

```python
from sandcorp_kit.privacy.retention import RetentionPolicy, LegalHold, DeleteRows, ScrubRows, DeleteFiles, register

register(RetentionPolicy(
    name="student.inactive",
    model=Student,
    basis_field="last_seen_at",     # 기준 시각 열
    period="3y",                    # 30d·6m·3y(1m=30일, 1y=365일)
    action="delete",                # delete | anonymize | archive
    anonymize={"name": "파기됨"},     # anonymize 일 때 열 → 묘비 값(개인정보 아님)
    legal_hold=(LegalHold(model=Payment, select=lambda s: Payment.objects.filter(...),
                          basis="전자상거래법 제6조", period="5y", since_field="paid_at"),),
    subject_links=lambda s: [ScrubRows(Notification.objects.filter(...), {"body": "파기됨"}),
                             DeleteFiles(StoredFile.objects.filter(...))],
))
```

- 주기 작업 `privacy.retention.purge`(매일 03:40, 테넌트마다)가 기한 지난 정보주체를 파기한다. 주기 작업(`kit_jobs`)이 없으면 등록이 `KitConfigError`. 같은 이름을 다시 등록하면 덮어쓴다(멱등).
- 한 정보주체의 파기 순서(어느 단계에서 죽어도 이어서 끝낼 수 있게): ① **원장에 먼저 적는다**(실패하면 아무것도 지우지 않고 그 배치를 중단) → ② DB 한 트랜잭션: 법정 보관 대상은 `HeldRecord` 로 옮겨 두고, 딸린 것(`subject_links`)·정보주체 행을 지우거나 익명화, `PurgedSubject`·`PurgeLog`·워터마크·감사 행·사건 → ③ 파일은 마지막에(실패해도 원장 줄이 남아 재적용이 지운다).
- 법정 보관 `LegalHold`: 정보주체가 파기돼도 `period` 가 끝날 때까지 `HeldRecord` 로 남고, 끝난 뒤 `release_holds` 가 파기한다. **보관 중 읽기는 `privacy.reveal` 스코프가 있어야** 한다 — 목록으로 읽는 `read_held` 와, 단건 조회 입구가 부르는 `PiiPolicy.check_held`(예: `payments.service.get_payment` — 스코프가 없으면 403, 읽으면 `detail={"held": true}` 접속기록 한 줄). 원장의 정책 이름은 처음 파기한 정책 그대로.
- 못 지운 파일: ③ 의 파일 삭제가 실패하면(저장소 오류) 파기 트랜잭션은 이미 커밋돼 있다. 지울 키는 같은 트랜잭션에 `PendingFile` 로 적어 두고, 지우면 뺀다. 행이 남아 있으면 `replay_state` 가 `files_pending` → `/readyz`·`kit_check` 가 막힌다. 다음 `run_policy`(주기 작업·`kit_privacy purge`)가 먼저 다시 지운다.
- `kit_privacy purge [--dry-run]` 은 같은 일을 지금 돌린다(`--dry-run` 은 건수만).

### 파기 원장 `privacy.ledger`

DB 밖 추가 전용 기록. 백업에서 DB 를 복원해도 원장은 그대로라 「이미 파기한 사람」을 다시 지울 수 있다. 줄 하나(JSON)가 정보주체 한 행 — 원문 없이 내부 키만.

```json
{"id": "<ULID>", "tenant": "<테넌트 id>", "model": "app.Model", "pk": "<기본 키>",
 "policy": "<정책 이름>", "action": "delete|anonymize|archive", "purged_at": "<ISO>",
 "files": ["<저장소 키>"], "values": {"열": "묘비 값"},
 "links": [{"model": "app.Model", "pk": "<기본 키>", "action": "delete|scrub", "values": {}}],
 "holds": [{"model": "app.Model", "pk": "<기본 키>", "basis": "<근거>", "until": "<ISO>"}]}
```

`links`·`values`·`holds` 는 설계의 줄 모양에 더한 열이다(명세와 다름) — 복원 뒤 같은 변경을 그대로 되풀이하려면 어느 행의 어떤 열을 무엇으로 바꿨는지, 어느 행을 언제까지 법정 보관으로 남겼는지 알아야 한다. `release_holds` 가 쓰는 만료 파기 줄은 `model`·`pk` 가 보관 행(예: 결제)이고 `policy` 는 처음 파기한 정책 그대로라, 재적용은 줄의 `model` 이 정책의 모델일 때만 정책을 쓴다(아니면 `model` 로 지운다).

- 어댑터 인터페이스 `Ledger`: `append(entries)`(실패하면 예외 — 파기를 시작하지 않는다)·`read(since)`·`tail()`. 바인딩 `privacy.ledger`: `local`(계정 옵션 `ROOT` 폴더 아래 `_purge-ledger/<날짜>.jsonl`, `O_APPEND` 한 번+`fsync`)·`fake`(메모리, 시험용). 바인딩이 없으면 암묵 fake 라서 `DEMO_MODE`·`ALLOW_FAKE`·`TESTING` 밖에서는 보관 정책이 파기를 시작하지 못한다. 보관 정책을 하나도 등록하지 않은 설치는 이 자리를 점검하지 않는다.
- 복원 뒤 재적용 `kit_privacy reapply-purges --ledger <폴더> [--since YYYY-MM-DD]` — 원장을 순서대로 읽어 같은 파기를 다시 한다(이미 된 줄은 건너뛴다, 멱등). 끝나면 표지 파일을 지운다. 정보주체 줄은 `holds` 의 표지(`HeldRecord`)를 보관 행이 DB 에 있을 때 되살린다 — 파기 전 백업을 복원해도 보관 중인 결제가 만료 파기에서 빠지지 않는다.
- 복원을 알아채는 길: DB 의 워터마크(`PurgeWatermark`, 마지막으로 적용한 원장 줄 id)가 원장 끝보다 뒤처졌으면 `pending`, 원장을 못 읽으면 `ledger_unavailable`, 복원 스크립트가 `PRIVACY.PURGE_REPLAY_MARKER`(또는 `KIT_PURGE_REPLAY_MARKER`) 파일을 세워 두었으면 `marker`, 파기는 커밋됐는데 못 지운 파일이 남아 있으면 `files_pending`. 넷 다 `/readyz` 의 `privacy` 항목을 `purge_replay_<상태>` 로 503 으로 만들고, `kit_check` 도 실패한다 — 재적용 전에는 트래픽을 받지 않는다.
- 설정 `PRIVACY.BACKUP_RETENTION`(기본 `6m`), `PRIVACY.PURGE_REPLAY_MARKER`(기본 없음).

## 설정

```python
SANDCORP_KIT = {
    "PRIVACY": {
        "ACCESS_LOG_RETENTION": "1y",   # 1년 이상
        "REQUIRE_REASON": True,         # 내보내기·다운로드 사유 필수
        "REQUIRE_REVEAL_REASON": False, # 단건 원문 열람 사유(rrn 은 늘 필수)
        "REVIEW_BULK": 1000,
        "OFFICE_HOURS": "09:00-18:00",
        "BACKUP_RETENTION": "6m",       # 키 폐기까지 기다리는 백업 보관 기간
        "PURGE_REPLAY_MARKER": "",      # 복원 스크립트가 세우는 표지 파일 경로
    }
}
```

## 시스템 점검

| id | 뜻 |
|---|---|
| `kit_privacy.E001` | `ACCESS_LOG_RETENTION` 이 틀렸거나 1년보다 짧다 |
| `kit_privacy.E002` | `audit` 앱이 없다(privacy 는 감사가 필요하다) |
| `kit_privacy.E003` | `secret` 과 `pii` 를 함께 표시한 필드 |
| `kit_privacy.E004` | `pii="rrn"` 인데 `legal_basis` 가 없다 |
| `kit_privacy.E005` | `pii="rrn"` 열이 `EncryptedField` 가 아니다 |

## 사건 · 감사

- 사건 `privacy.data.revealed`(`model`, `id`·`count`, `fields`) — 원문 없음. 이름은 `<모듈>.<대상>.<과거형>` 규칙 때문에 설계의 `privacy.revealed` 를 세 마디로 늘렸다(명세와 다름). 감사 행의 `action` 은 설계 그대로 `privacy.revealed`.
- 사건 `privacy.data.purged`(`policy`, `model`, `count`) — 정책별 파기 한 배치마다 파기 트랜잭션 안. 법정 보관이 끝나 파기한 묶음은 `policy="legal_hold.expired"`, `model="*"`. 정보주체 식별자·값은 싣지 않는다. 감사 행 `action="privacy.purged"`(`meta.policy`·`meta.count`).
- 스코프: `privacy.reveal`(원문), `privacy.read`(접속기록 조회·점검). 데모 `admin` 역할이 둘 다 갖고, `registrar`(교무)는 연락처 읽기(`student.read_contact`)만 있어 마스킹으로만 본다.

## 남은 것

- 데모 수강생 정책이 건드리지 않는 것: 서명한 계약서(`Document` contract·`SignRequest`·`Signature`) — 계약 기록이라 법정 보관 대상인데, `Document` 는 `SignRequest`(PROTECT)가 매달려 있어 만료 때 `release_holds` 의 단순 삭제로는 못 지운다. 딸림 행까지 지우는 만료 파기는 후속.
- 정보주체에 묶이지 않는 `ImportJob` 원본·오류 파일(여러 사람이 한 파일에 든다)은 정책이 수강생별로 고르지 못한다 — 가져오기 파일의 보관 기간으로 따로 정한다(후속).

## 시험 기준

마스킹 벡터 / 필드 표시 + 정책 없음에서 M0 필드 공개 그대로 / 목록·MCP·내보내기·감사·로그·AI 입력에 원문 없음 / 스코프 없이 원문 요청 403 / `rrn` 사유 필수 / 내보내기 사유 없음 400·마스킹·`reveal=1` 스코프 / 마스킹 파일 되올림 `masked_value` / 접속기록 수정·삭제 거부·행 하나를 DB 에서 고치면 사슬 검사 실패 / 보관 파기가 앞쪽만 지우고 닻 뒤 변조를 찾음 / 테넌트 격리 / `repr`·오류 본문에 원문·사유 없음 / extras 없는 설치에서 앱이 켜짐 / 봉인 벡터·다른 열로 옮긴 암호문·변조 거부·키 id 만 오류에 / 블라인드 인덱스 검색(정규화)·`exact` 외 거부 / 회전→`retire`→`destroy`(보관 기간 전 거부)·복구 키 복원 / 파기 원장 먼저 쓰기(실패하면 아무것도 안 지움)·딸린 것·법정 보관·테넌트 격리 / 원장 재적용 멱등·`/readyz` 503.
