# 적합성 시험 벡터

`<모듈>/<이름>.json` — 입력과 기대 출력. 모든 언어 구현(Django·Spring)이 같은 파일을 읽어 시험한다.

## 파일 모양

```json
{
  "vector": "core/tenant-isolation",
  "spec": "spec/modules/core.md#tenantscoped",
  "description": "한 줄 설명",
  "fixtures": { "...": "시험마다 새로 까는 자료. 이름(키)으로 서로 가리킨다" },
  "cases": [
    { "name": "snake_case_고유_이름", "...": "입력", "expect": { "...": "기대 출력" } }
  ]
}
```

| 키 | 규칙 |
|---|---|
| `vector` | `<모듈>/<파일 이름>`(확장자 없음) |
| `spec` | 이 벡터가 고정하는 규약 문서와 절 |
| `fixtures` | 벡터마다 모양이 다르다. 행은 **이름**으로 적고 id 는 적지 않는다 — 구현이 만든 id 를 이름에 대응시킨다 |
| `cases[].name` | 파일 안에서 고유. 시험 id 로 쓴다 |
| `cases[].expect` | 기대 출력. 정의되지 않은 키는 없다 — 구현은 키를 모두 확인한다 |

- 실행기는 사례마다 `fixtures` 를 새로 깐다(사례끼리 상태를 나누지 않는다).
- 실행기는 모르는 `op`·키를 만나면 **시험 실패**로 다룬다(건너뛰지 않는다).
- 오류 기대값은 오류 형식의 `error` 코드(`{"error": "<code>"}`)다.
- 행 목록 기대값은 픽스처 이름의 **정렬된** 배열이다.
- 사람 이름·전화는 가상 값만(`가상 학생 1`, `010-0000-xxxx`).
- 외부 응답 고정본은 `<모듈>/recorded/<제공자>/` 에 둔다(§0, D3).

## 목록

| 파일 | 고정하는 것 | Django 실행기 |
|---|---|---|
| `core/tenant-isolation.json` | `TenantScoped` 우회·교차 FK | `django/tests/core/test_vectors_core_isolation.py` |
| `core/tenant-resolution.json` | 요청 테넌트 문맥 해석·멤버십 | `django/tests/core/test_vectors_core_resolution.py` |
| `core/list-query.json` | 목록 쿼리·필드 공개(검색·필터·정렬·집계의 필드 권한) | `django/tests/core/test_vectors_core_list.py` |
| `core/outbox-retry.json` | Outbox 재시도 간격과 dead 시점 | `django/tests/core/test_core_outbox.py` |
| `core/errors.json` | 오류 갈래 다섯(Rejected·NotFound·Conflict·NotPermitted·Transient)의 HTTP 응답·`Retry-After` | `django/tests/core/test_vectors_core_compat_errors.py` |
| `core/compat/errors/http.json` | 옮기기 전 키트 오류 클래스마다 HTTP 응답(상태·본문·머리·보안·신호) | `django/tests/core/test_vectors_core_compat_errors.py` |
| `core/compat/errors/mcp-tool.json` | 옮기기 전 MCP 도구 오류 결과와 감사 | `django/tests/core/test_vectors_core_compat_errors.py` |
| `core/compat/errors/worker.json` | 옮기기 전 Outbox·JobRun 이 예외를 받았을 때의 상태·재시도, 만료 회수·재시도 대기 행의 `lookup` 구별(E1 #80 회귀) | `django/tests/core/test_vectors_core_compat_errors.py` |
| `core/compat/errors/direct.json` | 옮기기 전 웹훅·readyz 직접 오류 응답 | `django/tests/core/test_vectors_core_compat_errors.py` |
| `core/compat/notify-message/message.json` | Message 보존 계약 — notify.send 처리기의 send·lookup·failed 가 Message·Outbox 에 남기는 결과(전이표 밖) | `django/tests/notify/test_vectors_core_compat_notify_message.py` |
| `core/compat/transitions/outbox.json` | 옮기기 전 Outbox 집기 경계(만료 정각·1ms 뒤·due 경계), 임대 5분, 늦은 마감 쓰기·묶음 임대 넘김(E2 #81 회귀) | `django/tests/core/test_vectors_core_compat_transitions.py` |
| `core/compat/transitions/jobrun.json` | 옮기기 전 JobRun 집기 경계(재시도 대기·만료·부모 무임대), 임대 길이(본문 `LEASE_MARGIN + timeout`·부모·미등록 `LEASE_MARGIN`) | `django/tests/core/test_vectors_core_compat_transitions.py` |
| `core/outbox/transitions.json` | Outbox 전이표 `as_table()`(`requeue` 수동 간선 포함) | `django/tests/core/test_core_transitions_outbox_jobrun.py` |
| `jobs/transitions.json` | JobRun 전이표 `as_table()` | `django/tests/core/test_core_transitions_outbox_jobrun.py` |
| `commerce/request-bodies.json` | 상품·SKU·재고·장바구니 HTTP 본문 → 서비스에 넘기는 값 또는 오류 칸(DB 없음) | `django/tests/commerce/test_vectors_commerce_bodies.py` |
| `payments/request-bodies.json` | 결제 시작·승인·수동 승인·정산 조정 HTTP 본문 → 서비스에 넘기는 값 또는 오류 칸(DB 없음) | `django/tests/payments/test_vectors_payments_bodies.py` |
| `payments/prorate.json` | 일할 계산 입력 → `{used, refundable}`, 오류 입력 | `django/tests/payments/test_payments_prorate.py` |
| `payments/transitions-payment.json`·`payments/transitions-refund.json` | Payment·Refund 전이표 `as_table()` | `django/tests/payments/test_payments_transitions.py` |
| `documents/transitions.json` | Document 전이표 `as_table()` | `django/tests/documents/test_documents_transitions.py` |
| `inquiry/transitions.json` | Inquiry 전이표 `as_table()` | `django/tests/inquiry/test_inquiry_transitions.py` |
| `mailbox/transitions.json` | MailConnection 전이표 `as_table()`(`connected`⇄`needs_reconnect`, 둘 → `disconnected`) | `django/tests/mailbox/test_mailbox_states.py` |
| `documents/render.json`·`documents/boundary.json` | 내장 견적서·정산서의 글자·쪽 수·글꼴(`pypdf` 추출), 바깥 자원 정책 사례(`file:`·`http:`·`data:`·경로 탈출·남의 파일) | `django/tests/documents/test_documents_render.py` |
| `core/transitions/kit-testapp-ticket.json` | 전이표 `as_table()` 모양 — 시험 모델 Ticket(임대 만료 회수·ANY·manual) | `django/tests/core/test_core_transitions.py` |
| `notify/sms-length.json` | SMS·LMS 길이(EUC-KR 바이트)·인코딩 불가 글자 위치 | `django/tests/notify/test_vectors_notify_length.py` |
| `notify/solapi-webhook.json` | 솔라피 결과 웹훅 서명·시각 창·테넌트·중복 → 상태 조회·대체 발송 | `django/tests/notify/test_notify_solapi.py` |
| `jobs/cron.json` | cron 식의 직전·다음 회차·틀린 식 거부 | `django/tests/jobs/test_vectors_jobs_cron.py` |
| `ai/cost.json` | AI 비용(usage × 단가 × 환율, 0.0001원 올림)·최대 비용 예약액·한도 달(`BUDGET_TZ`) | `django/tests/ai/test_vectors_ai_cost.py` |
| `usage/cost.json` | 사용량 비용(usage × 단가, USD 소수 6자리 올림)·단가 조회(`provider:model` → `model`, 모르는 모델은 `null`) | `django/tests/usage/test_vectors_usage.py` |
| `usage/window.json` | 일 창 키·끝(`USAGE["TZ"]` 달력, KST 자정 경계)·`Retry-After` 올림 초 | `django/tests/usage/test_vectors_usage.py` |
| `sheets/export-cells.json` | 내보내기 칸 규칙·수식 방지(xlsx 문자열 칸, CSV `'`) | `django/tests/sheets/test_vectors_sheets_export.py` |
| `sheets/import-cells.json` | 가져오기 칸 읽기(전화·엑셀 일련번호·`1,000원`·수식 칸 거부) | `django/tests/sheets/test_vectors_sheets_import.py` |
| `sheets/import-files.json` | 오류 좌표 — `import/*.xlsx` 마다 `[{row, column, code}]` 집합 | `django/tests/sheets/test_vectors_sheets_import.py` |
| `audit/hash-chain.json` | 감사 해시 사슬의 해시 입력(정규 JSON)과 `row_hash` | `django/tests/audit/test_audit_chain.py` |
| `privacy/masking.json` | 개인정보 종류별 마스킹(`mask`)·글 속 번호 걸러내기(`scrub_text`)·마스킹 값 되올림 판별(`looks_masked`) | `django/tests/privacy/test_vectors_privacy_masking.py` |
| `privacy/encrypted-field.json` | 필드 암호화 — 봉인 값 모양(`enc1:<kid>:…`)·고정 nonce 값·블라인드 인덱스 정규화와 `<id>:<hex>` | `django/tests/privacy/test_vectors_privacy_encrypted_field.py` |
| `audit/nul-replace.json` | 감사 쓰기 직전 문자열(키·값, 중첩)의 NUL → `\u0000` 치환, 바꾼 뒤 같아지는 키의 `#2` 접미 | `django/tests/audit/test_audit_chain.py` |
| `perm/scopes.json` | 스코프 문법·보유·덮음·교집합 | `django/tests/perm/test_vectors_perm_scopes.py` |
| `perm/roles.json` | 역할 배정·복제·고치기·보호 규칙과 보안 기록 | `django/tests/perm/test_vectors_perm_roles.py` |
| `auth/totp.json` | TOTP 코드(RFC 6238 값)와 칸 받기·재생 거부 | `django/tests/auth/test_vectors_auth_totp.py` |
| `auth/social.json` | 소셜 로그인 콜백 — 제공자 셋 성공과 단계별 거부 | `django/tests/auth/test_vectors_auth_social.py` |
| `auth/resource-token.json` | 자원 서버 액세스 토큰 검증 — 받음과 거부 사유 | `django/tests/auth/test_vectors_auth_resource.py` |
| `auth/authorization.json` | 인가 서버 authorize·token·refresh — PKCE·`resource` 결속·코드/리프레시 재사용, CIMD 스코프 교집합 | `django/tests/auth/test_vectors_auth_authorization.py` |
| `auth/cimd-fetch.json` | CIMD 문서 받기 — SSRF 방어와 문서 검사 사유 | `django/tests/auth/test_vectors_auth_cimd.py` |
| `mcp/2025-11-25/transport.json` | MCP 전송 — 판 협상·202·405·배치·판 헤더·Origin·`aud`·413, 도구 목록 거르기·호출, 403 의 바깥 스코프 이름 | `django/tests/mcp/test_vectors_mcp.py` |
| `mcp/2025-11-25/model-tools.json` | 모델 도구 — keyset cursor(NULL 끝·위조·다른 쿼리)·쓰기 허용 목록·테넌트 격리·`confirm_token`(인자·사용자 결속, 300초, 1회) | `django/tests/mcp/test_vectors_mcp_model_tools.py` |
| `slack/signature.json` | Slack v0 서명 — 맞음·틀림·±300초 창 경계·머리 없음/모양 틀림(키·시각·본문·`valid_now` 서명은 Slack 공식 문서 예시 그대로, 나머지 서명은 거기서 파생) | `django/tests/slack/test_vectors_slack.py` |
| `slack/transitions.json` | SlackInstallation 전이표 `as_table()` | `django/tests/slack/test_slack_oauth.py` |
| `slack/block-actions.json` | interactivity `block_actions` → 테넌트(`team.id` 로만)·Outbox 한 줄·무시·거부 | `django/tests/slack/test_vectors_slack.py` |
| `slack/link-denied.json` | 사람 잇기 — 이어짐 또는 거부 이유·본인에게만 보이는 글(계정 유무를 가르지 않음) | `django/tests/slack/test_slack_denials.py` |
| `slack/events.json` | Events 입구 — 앱 제거·봇 토큰 폐기는 `needs_reconnect`(재전송은 한 번), 사용자 토큰 폐기·그 밖 사건·설치 전 사건·모르는 team 은 변화 없음 | `django/tests/slack/test_slack_invalid.py` |
| `slack/card-delivery.json` | 카드 게시 재시도 표(일시 오류 8번째 `dead`·채널 오류 곧바로 `dead`)와 다시 그리기 순번(옛 `seq` 건너뜀) | `django/tests/slack/test_slack_cards.py` |

### `core/tenant-isolation.json`

`fixtures`: `tenants`(이름 → `slug`), `students`·`courses`·`bookings`(이름 → `tenant`·필드, FK 값은 픽스처 이름).
사례 입력: `tenancy`(`single`·`multi`), `context`(테넌트 이름 또는 `null`), `op`, `model`(`booking`·`course`),
`target`(행 이름), `values`(필드 → 값. FK 필드(`course`·`student`·`tenant` 와 그 `_id`)의 값은 픽스처 이름),
`relation`, `filter`.

| `op` | 하는 일 |
|---|---|
| `list` | 기본 매니저 전체 |
| `base_list` | base 매니저 전체(거르지 않음) |
| `get_scoped` | `get_scoped(model, target.id)` |
| `reverse_fk` | `target.<relation>` 역참조 전체 |
| `forward_fk` | `target.<relation>` 정방향 FK |
| `join_filter` | 기본 매니저 `filter(<filter>)` |
| `queryset_update` | 기본 매니저 `filter(id=target).update(values)` |
| `bulk_update` | DB 에서 읽은 `target` 에 `values` 를 얹어 기본 매니저 `bulk_update` |
| `scoped_update` | `scoped_update(<거르지 않은 target 쿼리>, values)` |
| `scoped_bulk_update` | DB 에서 읽은 `target` 에 `values` 를 얹어 `scoped_bulk_update` |
| `scoped_bulk_update_forged` | `target` 의 id 에 `values` 만 실은 새 객체로 `scoped_bulk_update` |
| `scoped_bulk_create` | `values` 로 새 객체 하나를 `scoped_bulk_create` |
| `save` | DB 에서 읽은 `target` 에 `values` 를 얹어 저장 |
| `save_new` | `values` 로 새 객체를 저장 |
| `save_forged` | `target` 의 id 에 `values` 만 실은 새 객체를 저장 |

`expect`: `ids`(행 이름 배열) · `rows`(영향 행 수, 저장은 1) · `error`(`tenant_required`·`cross_tenant_reference`·`not_found`),
그리고 언제나 확인하는 `changed`(값이 바뀐 픽스처 행 이름, 없으면 `[]`)·`created`(늘어난 행 수, 없으면 0).

### `core/tenant-resolution.json`

`fixtures`: `tenant_domain`(서브도메인 바탕), `tenants`(이름 → `slug`·`status`), `users`(이름 → 테넌트별 멤버십 상태).
사례 입력: `tenancy`, `request` — `token`(검증된 토큰 claim `tenant`), `header`(`X-Tenant`), `subdomain`(`<값>.<tenant_domain>`),
`session`(로그인한 사용자 이름). 모두 생략할 수 있다.

`expect`: 성공이면 `status: 200`·`tenant`(문맥 테넌트 slug 또는 `null`)·`principal`(`null` 또는 `user`·`kind`·`via`·`membership`(멤버십 id 가 있나)),
거부면 `status`·`error`.

### `core/list-query.json`

`fixtures`: `tenants`, `field_rules`(`<모델>.<필드>` → `read_scope`·`secret` — 실행기는 모델 선언과 같은지 먼저 확인한다),
`students`·`courses`·`bookings`(이름 → `tenant`·필드, FK 값은 픽스처 이름), `lists`(이름 → 목록 정의
`model`·`fields`·`search`·`filters`·`sorts`·`group_by`, 「목록 정의」 그대로).
사례 입력: `context`(문맥 테넌트 이름), `scopes`(주체 스코프 배열), `list`(목록 정의 이름), `query`(인자 이름 → 문자열 값).

`expect`:

- 목록: `status: 200`·`items`(행 이름 배열, **응답 순서 그대로** — 정렬하지 않는다)·`total`·`page`·`page_size`·`keys`(항목 키의 정렬된 합집합, 모든 항목이 같은 키를 가진다. 항목이 없으면 `[]`)
- 집계: `status: 200`·`groups`(`key` 의 FK 값은 픽스처 이름)·`total`
- 거부: `status: 400`·`error: "invalid_filter"`·`fields`(인자 이름 → `["invalid_filter"]`)

### `privacy/masking.json`

`fixtures`: 없음. 세 묶음 — `mask`(`kind`·`input` → `expect`, 규칙은 spec/modules/privacy.md 「마스킹」), `scrub_text`(`input` → `expect`, 글 속 주민번호·전화·메일 꼴만 걸러낸다), `looks_masked`(`input` → `expect` 불리언 — 가져오기가 되올린 마스킹 값을 알아보는 규칙). `mask` 는 종류 일곱 개를 모두 덮는다.

### `audit/hash-chain.json`

`fixtures`: 없음. 사례 입력 `row` 는 해시 입력 객체 그대로다(spec/modules/audit.md 「해시 사슬」의 19개 키).
실행기는 `row` 로 감사 행을 만들고(`at` 은 시각으로 읽는다) 해시 입력을 다시 뽑아 `row` 와 같은지 본 뒤 해시를 낸다.

`expect`: `row_hash`(소문자 16진 64자), 있으면 `canonical`(정규 JSON 문자열 — 키 순서·이스케이프 확인용).

### `audit/nul-replace.json`

`fixtures`: 없음. 사례 입력은 `input`(JSON 값) 또는 순서가 중요한 키 충돌 사례의 `input_pairs`(`[[키, 값], …]`, 객체를 앞에서부터 읽은 순서). `expect` 는 저장되는 값, 쌍 사례는 `{"pairs": [[키, 값], …]}`. 문자열의 NUL 은 6글자 표지(역슬래시·`u0000`)로, 바꾼 뒤 같아진 키는 뒤의 것에 `#2`·`#3`… 을 붙인다(spec/modules/audit.md 「문자열의 NUL」). 바꾼 값의 해시는 `audit/hash-chain.json` 의 `row_with_replaced_nul` 이 고정한다.

### `perm/scopes.json`

`fixtures`: 없음. 사례 `op` 와 입력(spec/modules/perm.md 「스코프 문법」):

| `op` | 입력 | `expect` |
|---|---|---|
| `grammar` | `value` | `pattern`(가진 쪽에 둘 수 있나)·`scope`(구체 스코프인가) |
| `has` | `held`·`scope` | `allowed`(참·거짓) |
| `covers` | `held`·`wanted`(패턴 배열) | `covered`(위임 상한을 넘지 않나) |
| `intersect` | `a`·`b` | `scopes`(정렬한 패턴 배열, 덮이는 패턴 없음) |

### `perm/roles.json`

`fixtures`: `global_roles`(선언 → `PERM.ROLES`), `tenants`, `tenant_roles`(테넌트 이름·키·스코프), `members`(이름 → 테넌트·역할·`status`).
사례: `context`(테넌트 이름), `actor`(멤버 이름 또는 `system`), `op` 와 인자 — `list`, `assign`·`unassign`(`member`·`role`),
`disable`·`enable`(`member`), `update`(`role`·`scopes`), `clone`(`from`·`key`).

`expect`: `status`, 성공이면 동작에 맞는 결과 — `list` 는 `keys`, 배정·해제는 `roles`, `disable`·`enable` 은 `membership_status`, `update`·`clone` 은 `role` — 실패면 `error`,
그리고 `security` — 그 요청의 보안 기록 `{action, reason}` 또는 `null`. 실패한 사례 뒤 역할·배정·멤버십 상태는 사례 전과 같아야 한다.

### `auth/social.json`

`fixtures`: `users`(이름 → `email`), `identities`(제공자 → 사용자 이름 → 연결된 `provider_sub`), `subs`(제공자 → `as` 이름 → 제공자가 내주는 `sub`).
사례 입력: `provider`, `as`(로그인하는 사람), `tamper`. 녹화 고정본 `auth/recorded/<제공자>/` 를 재생하는 가짜 제공자로 시작 → authorize → 콜백.

| `tamper` 키 | 하는 일 |
|---|---|
| `callback_state` | 콜백 `state` 를 이 값으로 |
| `drop_attempt` | 세션의 시도를 지운다 |
| `advance` | 콜백 전에 시계를 초만큼 |
| `deny` | 사람이 동의하지 않음(`error=access_denied`) |
| `drop_code` | 콜백에서 `code` 를 뺀다 |
| `replay_code` | 다른 브라우저에서 이미 쓴 코드를 새 시도의 맞는 `state` 로 낸다 |
| `session_verifier` | 세션의 PKCE 검증자를 이 값으로 |
| `fake` | 가짜 제공자의 다음 응답 조작: `token_status`·`token_body`·`id_token`(클레임, `null` 은 지움)·`id_token_alg`·`id_token_exp_offset`·`userinfo_status`·`userinfo_body`·`network_down` |

`expect`: `status`(HTTP), `error`(오류 코드 또는 `null`), `reason`(`social_login_failed` 의 단계 또는 `null`), `signed_in`(콜백 뒤 세션이 로그인 상태인가).

### `auth/resource-token.json`

`fixtures`: `issuer`(`TRUSTED_ISSUERS` 한 항목), `token`(기본 클레임과 `lifetime`). `expect`: `accepted`, `reason`(거부 사유 또는 `null`).
사례 입력과 실행 순서는 파일의 `runner` 가 정한다: `claims`(덮어쓰기, `null` 은 지움), `typ`(`null` 이면 헤더 없음), `sign`, `audience`, `advance`, `rotate_after_warmup`, `jwks_down_after_warmup`.

### `auth/authorization.json`

`fixtures`: `resources`(→ `RESOURCES`), `clients`(`OAuthClient` 행), `verifier`(PKCE), `authorize`·`token`(기본 요청 인자). 사례마다 테넌트 `hanbit` 의 원장이 로그인한 브라우저로 돈다(동의 화면이 뜨면 allow). `cimd`(녹화한 CIMD 문서 `document` 와 그 `client`)는 CIMD 사례가 쓴다.
사례 입력: `authorize`·`token`·`refresh`(기본 인자 덮어쓰기, `null` 은 뺌), `repeat_token`(같은 코드로 두 번 교환), `reuse_refresh`(먼저 한 번 쓴 리프레시 토큰을 다시 냄).

`expect`: `stage`(`authorize`·`token`·`refresh` — 어느 단계의 응답을 보나), `status`(HTTP), `error`(OAuth `error` 또는 `null`), `redirect`(오류가 `redirect_uri` 로 돌아가나), `scope`(선택 — token 응답의 `scope`).

### `auth/cimd-fetch.json`

`fixtures`: `url`, `dns`(호스트 → IP 목록), `headers`, `document`. 사례 입력은 파일의 `runner` 가 정한다: `url`, `dns`(덮어쓰기, `null` 은 해석 실패), `replies`(주소 → `status`·`headers`·`seconds`·`timeout`·`pad_bytes`), `document`(덮어쓰기).
실행기는 가짜 해석기·연결기·시계를 꽂은 `SafeFetcher` 로 `fetch_metadata(url)` 을 부른다. 막힌 주소로는 연결하지 않아야 한다.

`expect`: `accepted`, `reason`(auth.md 「CIMD」 표의 사유 또는 `null`).

### `mcp/2025-11-25/transport.json`

MCP 벡터는 규격 판 폴더(`mcp/<판>/`) 아래에 둔다 — `vector` 값도 `mcp/2025-11-25/transport`.
`fixtures`: `server`(`resource`·`allowed_origins`·`name`·`version`), `other_resource`, `tokens`(이름 → `aud`·`scope`, 키트 인가 서버가 서명. `issuer` 가 있으면 `external_issuers` 의 그 발급자가 서명), `external_issuers`(이름 → `iss`·`jwks_uri`·`sub`·`scope_map` — `sub` 는 역할을 가진 사용자에 미리 연결),
`role_scopes`(호출 사용자 역할의 스코프), `tools`(`read_thing`·`write_thing` — 인자 `n` 정수 기본 1, 반환 `{"n": n}`, `read_thing` 은 `n > 10` 이면 도구 오류 `too_big`).
사례 입력은 파일의 `runner` 가 정한다: `method`, `headers`, `token`(이름 또는 `null`), `body`, `raw`, `pad_bytes`.

`expect`: `status`, `empty`(본문이 비어야 함), `kit_error`(core 오류 형식의 `error`), `www_authenticate`(헤더에 들어 있어야 할 조각),
`jsonrpc`(답 하나 또는 배열). 답 하나는 `id` 와 다음 중 하나: `result`(그대로 같음), `error_code`(+선택 `error_data` — 오류의 `data` 가 정확히 같음), `tool_names`(`tools/list` 이름 순서),
`structured`·`is_error`(`tools/call` 의 `structuredContent`·`isError`). `null` 인 키는 보지 않는다.

### `mcp/2025-11-25/model-tools.json`

`fixtures`: `tenants`, `members`(테넌트·역할·…), `courses`(`instructor` 는 멤버 이름), `bookings`(`course`·`student`·`starts_at` 또는 `null`, 만든 순서 = id 순서),
`tokens`(이름 → `member`·`scope`, `aud` 는 데모 MCP 자원), `tools`(데모 예약 `ModelToolset`).
사례는 `steps`(차례로 부르는 `tools/call`) — 걸음 키는 파일의 `runner` 가 정한다. 한 사례 안에서 DB·시계(초 단위 고정 시계)는 이어진다.

걸음의 `expect`: `error_code`·`fields`(JSON-RPC 오류와 `data.fields`), `tool_error`(`isError: true` 의 `error`),
`ids`·`next`(목록 항목의 예약 이름 순서, `next_cursor` 가 있는지), `structured`(`structuredContent` 에 들어 있어야 할 부분). `null` 인 키는 보지 않는다.

### `slack/signature.json`

`fixtures.signing_secret`. 사례: `body`(원본 본문 문자열)·`timestamp`·`signature`(머리 값, 없으면 그 머리가 없는 요청)·`now`(시계, epoch 초). `expect`: `{"ok": true}` 또는 `{"error": <code>, "status": <HTTP>}`. 키·시각·본문과 `valid_now` 의 서명은 Slack 공식 문서(Verifying requests from Slack)의 예시 그대로이고, 다른 사례의 서명은 그 본문·키에서 파생했다(`wrong_secret` 은 다른 키로 계산).

### `slack/block-actions.json`

`fixtures`: `tenants`(slug 목록)·`installations`(`tenant`·`team_id`). 사례: `payload`(객체 — 실행기가 `payload=<JSON>` 폼 본문으로 서명해 보낸다) 또는 `raw_payload`(문자열 그대로). `expect`: `outbox`(`null` 또는 `{topic, tenant, idempotency_key, payload}` 한 줄)·`absent`(Outbox 행 어디에도 없어야 할 글자)·`security`(남아야 할 보안 기록 action)·`error`+`status`(거부). 응답은 늘 빈 본문 200 이고 오류일 때만 위 `error`.

### `slack/link-denied.json`

`fixtures`: `tenants`·`installation`(`tenant`·`team_id`·`channel`·`slack_user_id`). 사례: `slack_user`(`users.info` 가 줄 사용자: `email`(없으면 null)·`restricted`·`ultra_restricted`·`deleted`·`bot`)·`user_team`(눌린 본문의 `user.team_id`, 기본 설치 team)·`members`(앱 쪽 멤버: `email`·`tenant`(기본 `hanbit`)·`membership`(기본 `active`)·`user_active`(기본 참)). `expect`: `{"linked": true}`(처리기 한 번) 또는 `{"reason", "ephemeral"}`(처리기 0회·`slack.link_denied` 의 `meta.reason`·누른 사람에게만 보이는 글 하나).

### `slack/card-delivery.json`

`fixtures`: `tenant`·`team_id`·`channel`·`channels_without_the_bot`(fake 에서 봇이 들지 않은 채널)·`target_id`. `post` 사례: `channel`(카드를 올릴 채널)·`runs`(워커를 돌리는 횟수, 매번 Outbox 의 `due_at` 을 당긴다)·`transient_failures`(앞 몇 번의 Slack 호출이 `ratelimited` 로 실패하나). `expect`: Outbox 줄의 `status`·`attempts`, 카드에 `ts` 가 생겼나 `posted`, 있으면 `error`(줄의 `last_error` 에 든 Slack 오류 이름). `draw` 사례: `drawn_seq`(이미 그린 순번)·`seq`(처리하는 줄의 순번). `expect`: `updated`(`chat.update` 를 불렀나)·`drawn_seq`(처리 뒤 값).

### `commerce/request-bodies.json`·`payments/request-bodies.json`

사례: `op`(부르는 서비스 함수), `body`(문자열이면 날 바이트, 아니면 JSON). `expect` 는 `{"call": {…}}`(서비스에 넘긴 인자) 또는 `{"error", "fields"}`. 실행기는 그 연산의 HTTP 길로 보내고 서비스는 DB 에 닿기 전에 끊는다(서비스의 값 검사는 실제로 돈다). 견줄 때 `true` 와 `1` 을 다르게 본다.

`notify/recorded/solapi/` 는 대행사 응답 고정본이다(문서 예시를 옮긴 것, 실계정 녹화는 L02).

`payments/recorded/portone/` 는 포트원 V2 응답 고정본이다(문서 예시를 옮긴 것, 실계정 녹화는 L01). 결제 조회(준비·결제됨·부분 취소·취소됨·실패·가상계좌 발급·취소 진행), 취소 응답, 오류(`PAYMENT_NOT_FOUND`·`PAYMENT_ALREADY_CANCELLED`·`CANCEL_AMOUNT_EXCEEDS_CANCELLABLE_AMOUNT`·인증 실패), 웹훅 본문을 담고 `django/tests/payments/test_payments_portone.py` 가 `FakeNetwork` 로 재생한다.

`payments/recorded/toss/` 는 토스페이먼츠 응답 고정본이다(문서 예시를 옮긴 것, 실계정·샌드박스 녹화는 L01). 승인·재조회·취소 응답, 오류 코드(`ALREADY_PROCESSED_PAYMENT`·`NOT_FOUND_PAYMENT`·`EXCEED_CANCEL_AMOUNT`·인증 실패), 상태 웹훅 본문을 담고 `django/tests/payments/test_payments_toss.py` 가 `FakeNetwork` 로 재생한다.

`mailbox/recorded/microsoft/` 는 Microsoft 로그인·Graph 응답 고정본이다(문서 예시를 옮긴 것, 실계정 녹화는 후속). 토큰 교환(`token`)·`invalid_grant` 오류·`/me`·Graph 오류 본문을 담고 `django/src/sandcorp_kit/mailbox/testing.py` 의 `FakeProviders` 가 `FakeNetwork` 위에서 값만 채워 내준다.
