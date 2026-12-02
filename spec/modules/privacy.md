# privacy — 개인정보 노출 통제 (M13 앞부분, `kit_privacy`)

필드에 `pii` 를 표시하면 목록·MCP·엑셀·감사·로그·AI 입력에서 **기본 마스킹**하고, 원문은 `privacy.reveal` 스코프와 `reveal()` 을 거쳐서만 나간다. 열람·다운로드는 모두 접속기록(`AccessLog`)에 남는다. HTTP 규약: [`openapi/privacy.yaml`](../openapi/privacy.yaml). 이 문서는 노출 통제(마스킹·해제·접속기록·점검)다 — 암호화·보관 파기는 이어지는 절(#31)에서 더한다.

## 표시와 훅

필드에 `FieldRule(pii=<종류>)` — 종류는 `name`·`phone`·`email`·`address`·`birth`·`account`·`rrn`. `read_scope`·`secret` 과 함께 둘 수 있다(`secret` 과는 시스템 점검 오류 `kit_privacy.E003` — 어떤 출력에도 나가지 않는 필드에 표시가 필요 없다). 읽기 스코프(M0 「필드 공개」)가 먼저 걸리고, 읽을 수 있는 필드만 마스킹이 걸린다.

코어는 `PiiPolicy`(`mask`·`scrub_input`·`is_masked`·`on_read`·`on_export`)만 알고, 앱 `kit_privacy` 가 `ready()` 에서 한 번(여러 번 불러도 같은 정책) 설치한다. **privacy 를 설치하지 않으면 표시는 아무 일도 하지 않고** M0 필드 공개 규칙만 돈다(벡터 `core/list-query.json`·`mcp/2025-11-25/model-tools-fields.json` 은 정책 없이 도는 쪽을 고정한다).

| 자리 | 동작 |
|---|---|
| `ListSpec` 목록·집계 | 표시 필드 값을 마스킹. `group_by` 로 개인정보 필드를 묶으면 키도 마스킹. 마스킹한 줄 수만큼 접속기록 `view`(대상 모델·건수·필드 이름, 원문 없음) |
| MCP keyset(`run_keyset`) | 출력은 마스킹. 커서는 서명만 한 것(암호화 아님)이라 개인정보 필드를 **정렬 키로 못 쓴다**(`invalid_filter`, `fields.sort`) |
| MCP 도구 한 건·수정 미리보기 | 목록과 같은 마스킹(`from` 값도) |
| 엑셀·CSV 내보내기 | 마스킹이 기본. [내보내기](#내보내기·다운로드·가져오기) 참고 |
| 감사 행 | 변경 전·후 값에 마스킹한 값만 저장 — 감사에 원문이 없다 |
| 로그 | `RedactSecrets` 가 `secret` 이름은 `***`, 개인정보 필드 이름의 값은 종류 규칙으로 마스킹. `name` 종류는 키 이름(`name` 등)이 너무 흔해 로그·감사 메타의 키 마스킹에서 뺀다(필드 표시로 이미 마스킹) |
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

## HTTP — `privacy_urls(<요청 → 주체>)`

| 길 | 스코프 | 뜻 |
|---|---|---|
| `GET access-log` | `privacy.read` | 접속기록 목록(최신순). `action`·`since`·`until`·`page`, 모르는 인자·틀린 값은 400 `invalid_filter` |
| `GET access-review` | `privacy.read` | 점검 보고서(위 `Review`). `since`·`until` |

수정·삭제 길은 없다. 테넌트는 요청 문맥 — 다른 테넌트의 기록은 보이지 않는다.

## 설정

```python
SANDCORP_KIT = {
    "PRIVACY": {
        "ACCESS_LOG_RETENTION": "1y",   # 1년 이상
        "REQUIRE_REASON": True,         # 내보내기·다운로드 사유 필수
        "REQUIRE_REVEAL_REASON": False, # 단건 원문 열람 사유(rrn 은 늘 필수)
        "REVIEW_BULK": 1000,
        "OFFICE_HOURS": "09:00-18:00",
    }
}
```

## 시스템 점검

| id | 뜻 |
|---|---|
| `kit_privacy.E001` | `ACCESS_LOG_RETENTION` 이 틀렸거나 1년보다 짧다 |
| `kit_privacy.E002` | `audit` 앱이 없다(privacy 는 감사가 필요하다) |
| `kit_privacy.E003` | `secret` 과 `pii` 를 함께 표시한 필드 |

## 사건 · 감사

- 사건 `privacy.data.revealed`(`model`, `id`·`count`, `fields`) — 원문 없음. 이름은 `<모듈>.<대상>.<과거형>` 규칙 때문에 설계의 `privacy.revealed` 를 세 마디로 늘렸다(명세와 다름). 감사 행의 `action` 은 설계 그대로 `privacy.revealed`.
- 스코프: `privacy.reveal`(원문), `privacy.read`(접속기록 조회·점검). 데모 `admin` 역할이 둘 다 갖고, `registrar`(교무)는 연락처 읽기(`student.read_contact`)만 있어 마스킹으로만 본다.

## 시험 기준

마스킹 벡터 / 필드 표시 + 정책 없음에서 M0 필드 공개 그대로 / 목록·MCP·내보내기·감사·로그·AI 입력에 원문 없음 / 스코프 없이 원문 요청 403 / `rrn` 사유 필수 / 내보내기 사유 없음 400·마스킹·`reveal=1` 스코프 / 마스킹 파일 되올림 `masked_value` / 접속기록 수정·삭제 거부·행 하나를 DB 에서 고치면 사슬 검사 실패 / 보관 파기가 앞쪽만 지우고 닻 뒤 변조를 찾음 / 테넌트 격리 / `repr`·오류 본문에 원문·사유 없음 / extras 없는 설치에서 앱이 켜짐.
