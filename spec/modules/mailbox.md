# mailbox — 메일함 연결 (M19, `kit_mailbox`)

테넌트가 Google(Gmail)·Microsoft(회사 계정) 메일 계정을 OAuth 로 연결하면 앱이 그 계정으로 메일을 보내고 폴더를 읽는다. 모듈은 연결·토큰 봉인·갱신·오류 가름·공급자 API 얇은 감쌈만 한다. 건·답장의 뜻·조회 주기·관리자 메일은 앱 몫.

Django 앱 `sandcorp_kit.mailbox`(extras `[mailbox]` httpx). 의존: core·audit·perm·privacy.

## 이름 모음

| 종류 | 이름 |
|---|---|
| 설정 | `SANDCORP_KIT["MAILBOX"]` = `REDIRECT_URI`·`RETURN_URL`·`STATE_TTL`(10m)·`GAP_DAYS`(7)·`ENDPOINTS` |
| 운영 키(계정 `OPTIONS`, 값은 운영 쪽) | `GOOGLE_CLIENT_ID`·`GOOGLE_CLIENT_SECRET`·`MICROSOFT_CLIENT_ID`·`MICROSOFT_CLIENT_SECRET` |
| 검토 환경 설정 `ENDPOINTS` 키 | `google_authorize`·`google_oauth`(token·revoke)·`gmail`·`ms_login`·`graph` — 기본 공식 주소 |
| Slot | `mailbox.provider`(`http`·`fake`) |
| 점검 | `kit_mailbox.E001` 필수 설정 빠짐 / `E002` 쓰는 공급자의 클라이언트 키 빠짐 / `E003` `ENDPOINTS` 가 기본값이 아닌데 `DEBUG`·`DEMO_MODE`·`ALLOW_FAKE` 모두 꺼짐 → 기동 거부 |
| 관리 명령 `kit_mailbox` | `status`·`disconnect`·`poll <연결> <폴더> [--ack]`(조회 한 번) / 검토: `fake-server`·`fake-put`(가짜 메일함에 넣기)·`fake-show`(폴더·스레드·머리)·`fake-revoke`(토큰 철회)·`fake-gap --days N`(끊긴 기간 당기기)·`fake-timeout`(다음 보내기 응답 끊기) |
| 신호 | `mailbox.connection.invalidated` — needs_reconnect 진입. 동기 신호(`emit`), 전이 트랜잭션 안, 전이 1행일 때만. payload `connection`·`reason`. 앱이 받아 관리자 메일을 보낸다 |
| 스코프 | `mailbox.manage`(연결·다시 연결·늘리기·끊기)·`mailbox.read` |
| 감사 | `mailbox.connected`·`reconnected`·`scope_extended`·`disconnected`·`invalidated`(이유 코드만). 보안 기록 `mailbox.account_taken`·`mailbox.state` |

## 데이터 모델

| 모델 | 칸 |
|---|---|
| `MailConnection`(`tenant` FK, TenantScoped 아님) | `provider`(google·microsoft)·`address`·`account_id`·`live_account_key`(`<공급자>:<account_id>`, 해제하면 null, 유일 — 해제 아닌 줄끼리)·`refresh_token`·`access_token`(`EncryptedField`, 필드 공개 `secret`)·`access_expires_at`·`scopes`·`status`·`reason`·`reason_at`·`connected_by`(user id)·`cursors`(폴더 id → delta 시작점·`ok_at`)·`last_ok_at` |
| `MailConnectState`(TenantScoped 아님) | `nonce`(유일)·`tenant`·`started_by`·`session_hash`(세션 키의 HMAC)·`provider`·`intent`(`connect`·`reconnect`·`extend`)·`connection`(후자 둘)·`expires_at`·`used_at` |

`status` 전이표(M0.2 ②): `connected`⇄`needs_reconnect`, 둘 → `disconnected`. 간선 `mark_invalid`·`reconnect`·`disconnect`(끝 상태, 토큰 지움). 해제 뒤 새 연결은 새 줄. 테넌트당 연결 수 제한은 없다.

## OAuth

- Google: `openid email https://www.googleapis.com/auth/gmail.send` 만(`access_type=offline`·`prompt=consent`). Microsoft: authority `organizations`, 첫 연결 `openid offline_access User.Read Mail.Send`, 범위 늘리기에 `Mail.Read` 를 더한다(Microsoft 만).
- 시작 `POST /kit/mailbox/connect/`·`<id>/reconnect/`·`<id>/extend/`(`mailbox.manage`·세션 CSRF) → `MailConnectState` 를 쓰고 `{"authorize_url"}`. `state` = `<nonce>.<서명>`(slack H02 와 같은 꼴). 서명은 nonce·테넌트·시작한 사람·세션을 묶는다.
- 콜백 `GET /kit/mailbox/oauth/callback/`(하나, 공급자는 state 줄에서). 순서: ① state 서명·존재·기한·`used_at` 조건부 UPDATE(1회)·세션 해시 일치·세션 주체가 시작한 사람이고 아직 `mailbox.manage` — 틀리면 `state_mismatch`. 테넌트는 state 줄에서만 ② `error=access_denied` → `cancelled`, `error_description` 이 `AADSTS65001`·`AADSTS90094` 로 시작 → `admin_consent_required`(관리자 동의 주소 `/v2.0/adminconsent?client_id&scope&redirect_uri` 를 돌려준다), 그 밖 오류·교환 실패 → `provider_error` ③ 코드 교환. 허락 범위가 요구 범위에 모자라면 `scope_missing`(토큰 버림) ④ 계정 식별: Google 은 토큰 응답의 ID 토큰 `sub`·`email`(`aud`·`iss`·`exp` 확인), Microsoft 는 `/me` 의 `id`·`mail`(비면 `userPrincipalName`) ⑤ 한 트랜잭션에서 줄을 쓴다. `connect`: 다른 테넌트가 그 계정을 연결 중이면 `account_taken`(보안 기록), 같은 테넌트가 이미 연결 중이면 `already_connected`. `reconnect`·`extend`: 계정 id 가 줄과 다르면 `account_mismatch`. 같으면 `reconnect`(상태 복귀·이유 비움)·`scopes` 갱신 ⑥ 감사.
- 끝은 `RETURN_URL?mailbox=connected|error&reason=<이유>`(+`consent_url`). 이유: `cancelled`·`state_mismatch`·`scope_missing`·`account_taken`·`provider_error`·`admin_consent_required`(+`already_connected`·`account_mismatch`).
- 끊기 `POST /kit/mailbox/<id>/disconnect/`·`disconnect()`: Google 은 `revoke` 호출(실패해도 끊기는 계속, 감사 `revoked=false`), Microsoft 는 철회 끝점이 없어 호출하지 않는다. 토큰을 지우고 `live_account_key` 를 null 로 둔다.

## 토큰 갱신

`ensure_access(connection)` 이 모든 공급자 호출 앞에서 돈다. `atomic` 안에서 줄을 `select_for_update` 로 **다시 읽고**, 접근 토큰이 아직 유효하면(만료 60초 전까지) 그대로 쓴다 — 그래서 동시에 둘이 와도 공급자 호출은 한 번. 아니면 갱신해 접근 토큰·만료를 쓴다. Microsoft 가 새 갱신 토큰을 주면 **같은 트랜잭션**에 저장한다. 갱신은 잠금 안에서 하므로 전송기 한도(`Limits.API`)가 잠금 상한이다. 실패 판정(아래 표)은 전이를 커밋한 뒤에 올린다.

## 오류 가름

| 신호 | 처리 |
|---|---|
| 토큰 끝점 `invalid_grant`, `AADSTS65001`·`consent_required`(Graph 동의 철회) | `mark_invalid` → `NotPermitted`(`mailbox_reconnect_needed`) |
| 범위 빠짐(토큰 범위 < 요구, Gmail·Graph 의 권한 부족 403) | 같음 |
| Gmail 403 `domainPolicy` | 같음(이유 `domain_policy`) |
| 401 | 갱신을 한 번 강제하고 같은 호출 다시. 또 401 이면 `Transient`(상태 그대로) |
| 403 `rateLimitExceeded`·`userRateLimitExceeded`, 429, 5xx, 시간 초과 | `Transient`(`Retry-After` 실음), 상태 그대로 |
| 요청을 보낸 뒤 응답을 잃음(보내기) | 효과 미상(core 「외부 효과」 `unknown`) — 앱이 `find_sent` 로 판정 |
| 그 밖 4xx | `Rejected`(`mailbox_bad_request`), 상태 그대로 |

`needs_reconnect`·`disconnected` 줄의 공급자 호출은 나가지 않고 `NotPermitted`(`mailbox_reconnect_needed`·`mailbox_disconnected`). 일시 실패로 돌릴지는 앱 몫.

## 공급자 API 감쌈

`MailboxClient` 한 곳이 공급자를 부른다(밖의 호출은 AST 시험이 막는다). Outbox 행은 앱이 쌓고 처리기가 부른다.

| 함수 | 공급자 호출 |
|---|---|
| `send_mime(conn, mime, reply_to=None)` | Gmail `users.messages.send`(raw) / Graph `sendMail`(MIME), `reply_to`(받은 메시지 id)가 있으면 `messages/{id}/reply`(MIME). 202·본문 없음이면 id 는 `None` |
| `list_folders(conn)` | Graph `me/mailFolders`(끝까지) |
| `delta(conn, folder)` → `DeltaPage(items, cursor, truncated)`, `ack_delta(conn, folder, cursor)` | Graph 폴더 `messages/delta`. `items` 는 머리만(공급자 id·`Message-ID`·`conversationId`·보낸·받는 이·`In-Reply-To`·받은 시각). `ack_delta` 는 앱이 처리한 뒤 시작점을 조건부로 쓴다. 시작점이 만료(410)면 `max(last_ok_at, 지금−GAP_DAYS)` 부터 새 delta 로 메우고, `last_ok_at` 이 그보다 오래면 `truncated=True` |
| `find_dsn(conn, since)` | 받은편지함에서 `report-type=delivery-status` 메일을 찾아 원 메일 머리(받는 이·`In-Reply-To`·`Message-ID`)를 돌려준다 |
| `find_sent(conn, to, in_reply_to, conversation_id, window)` | 보낸편지함에서 시각 창 안 메일을 받는 이·`In-Reply-To`·`conversationId` 로 걸러 **모두** 돌려준다(둘 이상이면 판정은 앱) |
| `get_message(conn, id)` *(작업자 추정)* | Graph `messages/{id}` — 머리와 본문 |

읽기 함수(`send_mime` 말고 전부)는 Microsoft 줄이고 `scopes` 에 `Mail.Read` 가 있어야 한다. 아니면 `FeatureUnavailable`(`mailbox_no_read`). 메일함을 고치는 호출은 없다.

## 입구 표

| 규칙 | OAuth 콜백(`connect`) | 콜백(`reconnect`·`extend`) | `ensure_access` | 보내기·조회 | 끊기 | 관리 명령·admin |
|---|---|---|---|---|---|---|
| state 결속 | 서명·1회·세션·사람·권한 | 같음 | — | — | `mailbox.manage` | — |
| 계정 유일 | `live_account_key` 유일 → `account_taken` | 계정 id 고정 | — | — | 키를 null | 쓰기 없음 |
| 같은 계정만 | `already_connected` | `account_mismatch` | — | — | — | — |
| 토큰 봉인 | `EncryptedField` | 같음 | 갱신 토큰도 같음 | 로그·오류에 토큰 없음 | 지움 | admin 은 `secret` 칸 제외, 명령은 토큰을 안 찍음 |
| 갱신 잠금 | —(새 줄) | 줄 잠금 | 잠금 안 다시 읽기 | `ensure_access` 경유 | — | `poll` 은 `ensure_access` 경유 |
| 오류 가름 | 교환 실패 → 이유 | 같음 | `invalid_grant` 등 → 전이 | 위 표 | 철회 실패는 무시 | `poll` 은 위 표 |

토큰·client secret·공급자 오류 본문은 로그·오류 메시지·감사 줄·Outbox payload·admin 에 쓰지 않는다(오류에는 상태·공급자 오류 코드만).

## 시험 이음매·검토 환경

- 시험: core `FakeNetwork` 위의 `mailbox.testing.FakeProviders`(가짜 Google·Gmail·Microsoft·Graph, 조건부로 답함)를 `mailbox.outbound.use_network(net)` 으로 꽂는다(`auth` 의 `use_network` 는 안 씀). `fake` 어댑터는 같은 세계를 직접 쓴다.
- 실행 중: `ENDPOINTS` 로 공급자 주소를 가짜 서버(`fake-server`, 한 프로세스)로 돌린다. `fake-*` 는 서버의 제어 끝점을 부른다. 그 주소는 앱 쪽 `OUTBOUND["ALLOW"]` 에도 더한다. 가짜 authorize 에서 고르는 것: 계정 고르기·거부·범위 일부·다른 테넌트에 연결된 계정·`AADSTS65001`.

## 시험

위치 `django/tests/mailbox/`. 벡터 `spec/vectors/mailbox/recorded/`: 공식 문서 응답 꼴(토큰·`/me`·delta·오류 본문) 고정본(§6.5 꼴). 실계정 시험 없음.

- state: 맞음 / 틀림 / 다른 세션 / 다른 테넌트 / 재사용·기한. 실패 이유 여섯.
- 계정 유일: 다른 테넌트 거부, 해제 줄은 안 막음. 같은 계정 다시 연결 / 다른 계정 거부. 범위 늘리기: 다른 계정·범위 모자람.
- 갱신 경합: 둘이 동시에 → 공급자 호출 한 번, 새 갱신 토큰은 같은 트랜잭션. 오류 가름 표 줄마다(상태 전이·신호 한 번).
- delta 만료 → 7일 메움·`truncated`. DSN·보낸편지함 찾기(0·1·둘 이상). 읽기 범위 없음 → `mailbox_no_read`.
- `ENDPOINTS` 를 바꾸고 `DEBUG`·`DEMO_MODE`·`ALLOW_FAKE` 모두 끄면 `E003`. 토큰이 로그·감사·오류·`repr` 에 없음. 입구 표.

## 범위 밖

푸시(웹훅 구독), Gmail 받기 전부(`gmail.readonly`·`labelAdded`·CASA), 개인 Microsoft 계정, 공유·위임 사서함, 앱 전용 권한, 메일함 쓰기(이동·삭제·읽음 표시).

## 후속 후보

OAuth state 서명·기록을 slack 과 공용화.
