# mailbox — 메일함 연결 (M19, `kit_mailbox`)

테넌트가 Google(Gmail)·Microsoft(회사 계정) 메일 계정을 OAuth 로 연결하면 앱이 그 계정으로 메일을 보내고 폴더를 읽는다. 모듈은 연결·토큰 봉인·갱신·오류 가름·공급자 API 감쌈만 한다. 건·답장의 뜻·조회 주기는 앱 몫.

`sandcorp_kit.mailbox`(extras `[mailbox]` — 추가 의존 없음, 공급자 호출은 core.outbound 전송기), 의존 core·audit·perm·privacy.

## 이름 모음

| 종류 | 이름 |
|---|---|
| 설정 | `SANDCORP_KIT["MAILBOX"]` = `REDIRECT_URI`·`RETURN_URL`·`STATE_TTL`(10m)·`GAP_DAYS`(7)·`ENDPOINTS` |
| 운영 키(계정 `OPTIONS`, 값은 운영 쪽) | `GOOGLE_CLIENT_ID`·`GOOGLE_CLIENT_SECRET`·`MICROSOFT_CLIENT_ID`·`MICROSOFT_CLIENT_SECRET` |
| 검토 환경 설정 `ENDPOINTS` 키 | `google_authorize`·`google_oauth`·`gmail`·`ms_login`·`graph` — 값은 그 끝점의 기준 주소(경로 접두 허용, 질의·조각 없음). 가짜 서버는 `<서버>/<키>/…` 로 받는다 |
| Slot | `mailbox.provider`(`http`·`fake`) |
| 점검 | `kit_mailbox.E001` 설정 빠짐 / `E002` 클라이언트 키 쌍이 반쪽(ID 만·secret 만) / `W001`(경고) 클라이언트 키 쌍이 하나도 없음 — 앱은 뜨고 메일함 연결만 꺼진다(hint 「메일함 연결이 꺼진다」) / `E003` `ENDPOINTS` 가 기본값과 다른데(또는 모양이 틀린데) `DEBUG`·`DEMO_MODE`·`ALLOW_FAKE`·`TESTING` 모두 꺼짐 → 기동 거부. 실행 중에도 `conf.endpoint()` 가 같은 규칙(`conf.differs_from_default` — 끝 `/` 를 뗀 값 비교)으로 `KitConfigError`. 기본값과 같은 값은 운영에서도 그대로 쓴다 |
| 관리 명령 `kit_mailbox` | `status`(줄마다 `id 공급자 주소 상태 [이유]` 한 줄, 토큰 없음)·`disconnect <연결>`(`<id> disconnected` 한 줄)·`poll <연결> <폴더> [--ack]`(조회 한 번 — 머리마다 `공급자id Message-ID 받은시각 보낸이` 한 줄, 끝줄 `<n> items truncated=<true|false>`, `--ack` 면 `acked` 를 더 찍고 시작점을 쓴다), 셋 다 `--tenant <slug>`(다중 테넌트 모드는 필수, 단일 모드는 생략, 없는 slug 는 `CommandError`). 다른 테넌트 줄은 `not_found` 로 `CommandError` / 검토(`DEBUG`·`DEMO_MODE`·`ALLOW_FAKE`·`TESTING` 중 하나가 켜진 곳만, 아니면 `CommandError`): `fake-server [--host --port --recorded]`(첫 줄 `fake-server http://<host>:<port>`)·`fake-put <계정> [--kind mail\|dsn\|sent --folder --folder-name --parent --folder-kind --message-id --at --from --sender-name --to --subject --in-reply-to --conversation --header 이름:값]`(`--header` 는 여러 번 — 표준 머리(`Message-ID`·`In-Reply-To`) 뒤에 준 순서대로 더하고 첫 `:` 앞이 이름(콜론이 없으면 `CommandError`), `--sender-name` 은 보낸 이의 표시 이름. `--folder` 가 아직 없으면 `--folder-name`·`--parent`(부모 폴더 id)·`--folder-kind`(아래 종류 값)로 만든다. 폴더 id 가 받은편지함이면 종류 기본값은 `inbox`)(`put <id>`)·`fake-show`(계정마다 `<키> <공급자> <주소> refreshable\|no-refresh-token`, 아래 폴더마다 부모·종류를 더해 `  <폴더> <스레드> <id> <Message-ID> <시각> <보낸이>`·`  sent <id> <Message-ID> <시각> <받는이>`)·`fake-revoke <계정>`(`revoked <계정>`)·`fake-gap --days N [--tenant]`(`gap N days: <n> connections` — 시작점 `ok_at` 을 당기고 서버가 그 계정의 옛 시작점을 410 으로 만료)·`fake-timeout`(`timeout armed` — 다음 보내기를 요청 뒤 응답 없이 끊음). 서버를 부르는 명령은 `--server <주소>`(없으면 `ENDPOINTS` 의 기준 주소)로 제어 끝점 `<서버>/_fake/show\|put\|revoke\|expire\|timeout` 을 부른다(core.outbound 문 경유, `OUTBOUND["ALLOW"]` 필요) |
| 돌아오는 질의 | `RETURN_URL?mailbox=connected\|error`, 오류면 `reason`, 그 뒤 `intent`(`connect`·`reconnect`·`extend`)·`connection`(연결 줄 id)·`consent_url` 순. 기존 키·순서는 그대로 두고 `intent`·`connection` 만 더했다 |
| 받은 메일 머리(`MessageHead`) | 기존 칸(`id`·`message_id`·`conversation_id`·`sender`·`to`·`in_reply_to`·`received_at`·`cc`·`bcc`)은 자리·뜻 그대로, 뒤에 기본값 있는 덧붙임 셋: `sender_name`(`from.emailAddress.name`, 없으면 `""`)·`headers`(`internetMessageHeaders` 원문 그대로 `((이름, 값), …)` — 이름 대소문자·순서·중복(`Received` 등)을 그대로 두고 값은 풀지 않는다)·`headers_truncated`(아래 상한에 걸려 `headers` 가 뒤가 잘렸으면 참) |
| 머리 상한 | `HEADERS_BYTE_LIMIT`=64KB — 머리마다 이름·값의 UTF-8 바이트를 더해 앞에서부터 담다가 합이 넘는 첫 머리에서 멈춘다(그 머리와 뒤는 버린다. 한 머리가 혼자 넘어도 같다). 오류로 만들지 않고 `headers_truncated=True` 로만 알린다. 한 쪽 50통이 모두 상한 근처여도 읽기 응답 한도(16MB) 안이다 |
| 폴더 값(`Folder`) | `id`·`name`·`parent_id`(최상위는 공급자가 준 사서함 뿌리 id)·`path`(뿌리에서 이 폴더까지의 표시 이름 튜플)·`kind`(없으면 `None`)·`truncated`(아래 한도로 아래를 내려가지 못했으면 참). 앞 셋의 자리·뜻은 그대로, 뒤 셋은 기본값이 있는 덧붙임 |
| 폴더 종류 값(`Folder.kind`) | Graph 잘 알려진 폴더 이름 그대로 — `inbox`·`sentitems`·`drafts`·`junkemail`·`deleteditems`·`archive`(`provider.FOLDER_KINDS`) |
| 폴더 한도 | `FOLDER_DEPTH_LIMIT`=10(뿌리 폴더가 깊이 1)·`FOLDER_COUNT_LIMIT`=1000(돌려주는 폴더 수의 상한) |
| 신호 | `mailbox.connection.invalidated`(needs_reconnect 진입). 동기 신호(`emit`), 전이 트랜잭션 안·1행일 때만, payload `connection`·`reason`. |
| 스코프 | `mailbox.manage`(연결·재연결·늘리기·끊기)·`mailbox.read`(`GET /kit/mailbox/`·`status`) |
| 감사 | `mailbox.connected`·`reconnected`·`scope_extended`·`disconnected`·`invalidated`. 보안 기록 `mailbox.account_taken` |

## 데이터 모델

| 모델 | 칸 |
|---|---|
| `MailConnection`(`tenant` FK, TenantScoped) | `provider`·`address`·`account_id`·`live_account_key`(`<공급자>:<account_id>`, 해제하면 null, 유일 — 해제 아닌 줄끼리)·`refresh_token`·`access_token`(`EncryptedField`, 필드 공개 `secret`)·`access_expires_at`·`scopes`·`status`·`reason`·`reason_at`·`connected_by`(user id)·`cursors`(폴더 id → `{link, ok_at}`(못 끝낸 묶음이면 `open_at` 이 더 붙는다) — delta 시작점 주소와 그 묶음을 연 첫 호출의 시각, `ack_delta` 가 씀. 시작점이 없는 폴더의 첫 호출은 `{since}` 하나만 적는다) |
| `MailConnectState`(TenantScoped 아님) | `nonce`(유일)·`tenant`·`started_by`·`session_hash`·`provider`·`intent`(`connect`·`reconnect`·`extend`)·`connection`(후자 둘)·`expires_at`·`used_at`. 새 연결을 시작할 때 기한이 지났거나 쓴 줄을 지운다 |

전이표(M0.2 ②): `connected`⇄`needs_reconnect`, 둘 → `disconnected`. 간선 `mark_invalid`·`reconnect`·`disconnect`(토큰 지움). `unscoped(reason=…)` 는 계정 유일 검사·콜백 줄 조회·admin 만, 그 밖은 문맥 테넌트 줄만 본다.

## OAuth

- Google: `openid email https://www.googleapis.com/auth/gmail.send` 만(`access_type=offline`·`prompt=consent`). 허락 범위에 `gmail.send` 가 없으면(세분 동의에서 뺌) `scope_missing`. 갱신은 범위를 다시 보내지 않고 새 갱신 토큰을 주지 않는다(저장한 것을 계속 쓴다). Microsoft: authority `organizations`, 첫 연결 `openid offline_access User.Read Mail.Send`, 늘리기 `Mail.Read` 추가.
- 미설정: 공급자 클라이언트 키 쌍(ID·secret)이 완전하지 않으면 연결 시작(`start_connect`·`start_reconnect`·`start_extend`, HTTP 는 `connect/`·`<id>/reconnect/`·`<id>/extend/`)은 `Rejected`(400, 코드 `mailbox_not_configured`) — 500 이 아니다. 콜백은 `?mailbox=error&reason=mailbox_not_configured`. `service.configured_providers() -> list[str]` 가 키 쌍이 완전한 공급자(`microsoft`·`google` 순)만 돌려준다(화면이 단추를 숨긴다). `GET /kit/mailbox/` 응답은 그대로다.
- 시작 `POST /kit/mailbox/connect/`·`<id>/reconnect/`·`<id>/extend/`(`mailbox.manage`·세션 CSRF) → `{"authorize_url"}`(`reconnect` 의 요청 범위는 줄의 `scopes`). 줄 tenant ≠ 요청 테넌트면 `NotFound`, `disconnected` 줄의 `reconnect`·`extend` 와 Google 줄의 `extend` 는 `Rejected`(`mailbox_not_allowed`). `extend` 의 요청 범위는 줄의 `scopes`(Microsoft 는 `offline_access` 를 앞에 붙임)에 `Mail.Read` 를 더한 것. `state`=`<nonce>.<서명>`(slack H02 꼴)이 nonce·테넌트·시작한 사람·세션을 묶는다.
- 콜백 `GET /kit/mailbox/oauth/callback/`(하나). 순서: ① state 서명·존재·기한·`used_at` 조건부 UPDATE(1회)·세션 해시 일치·세션 주체가 시작한 사람이고 아직 `mailbox.manage` — 틀리면 `state_mismatch`. 테넌트는 state 줄에서만 ② `error_description` 이 `AADSTS65001`·`90094` 로 시작 → `admin_consent_required`(동의 주소 `/organizations/v2.0/adminconsent`, `redirect_uri` 는 `RETURN_URL` — 성공 응답에 `code` 가 없어 콜백이면 state 오류.), 그 밖 `access_denied` → `cancelled`, 다른 오류 → `provider_error` ③ 교환. 허락 범위가 모자라면 `scope_missing`(토큰 버림) ④ 계정 식별: Google 은 ID 토큰 `sub`·`email`(토큰 끝점에서 직접 받은 것만 쓴다 — OpenID Connect 문서대로 그 경우 서명 검증은 생략하고 `iss`(`https://accounts.google.com`·`accounts.google.com`)·`aud`(우리 client id)·`exp` 만 확인, 틀리면 `provider_error`), Microsoft 는 `/me` 의 `id`·`mail`(비면 `userPrincipalName`) ⑤ 한 트랜잭션에서 줄을 쓴다(줄 tenant == `state.tenant`). `connect`: 다른 테넌트가 그 계정을 연결 중이면 `account_taken`(보안 기록), 같은 테넌트면 `already_connected`. `reconnect`·`extend`(같은 길): `extend` 는 돌아온 범위에 `Mail.Read` 도 있어야 한다(없으면 `scope_missing`, 토큰 버림). 계정 id 가 줄과 다르면 `account_mismatch`, 같으면 토큰·만료·`scopes` 를 쓰고 `needs_reconnect` 면 `reconnect` 간선(상태 복귀·이유 비움), `connected` 줄은 상태 그대로 ⑥ 감사(`extend` 는 `scope_extended`, 더해진 범위 이름 `added`).
- 끝은 `RETURN_URL?mailbox=connected|error&reason=<이유>`(+`consent_url`)에 state 에 묶인 값만 더한다: `intent`(그 state 의 뜻), `connection`(`reconnect`·`extend` 는 시작한 줄의 id, 새 연결은 성공해 만든 줄의 id). 값은 ① 세션·시작한 사람 확인이 지난 뒤에만 실리고 — 그 앞의 `state_mismatch` 에는 둘 다 없다 — 쿼리 문자열이나 공급자 응답이 아니라 state 줄에서만 읽는다. 새 연결이 `account_taken`·`already_connected`·`cancelled`·`provider_error` 처럼 줄을 만들기 전에 끝나면 `connection` 은 없다(다른 테넌트가 가진 줄 id 를 보이지 않는다). 실패 응답에도 같은 규칙으로 `intent`(와 있으면 `connection`)가 실린다.
- 끊기 `POST /kit/mailbox/<id>/disconnect/`(`mailbox.manage`·세션 CSRF → `{"id","status"}`)·`disconnect(principal, id)`: 줄 tenant ≠ 요청 테넌트면 `NotFound`, 이미 `disconnected` 면 `IllegalTransition`(409). 한 트랜잭션에서 `disconnect` 간선(토큰·만료 지움, `live_account_key` null)과 감사 `mailbox.disconnected`(`revoked`). Google 은 갱신 토큰을 `POST oauth2.googleapis.com/revoke`(폼 `token`)로 철회한다 — 실패·시간 초과여도 끊기는 계속하고 감사 `revoked=false`. Microsoft 는 앱 단위 철회 API 가 없어 부르지 않는다(감사에 `revoked` 없음). 관리 명령은 시스템 주체(`cli:…`)로 `mailbox.manage` 검사 없이 부른다.
- 다시 연결 시작은 요청 범위로 줄의 `scopes`(Microsoft 는 `offline_access` 를 앞에 붙임)를 보낸다. 시작 뒤 콜백 전에 줄이 끊기면 콜백 ⑤ 는 토큰을 쓰지 않고 `state_mismatch` 로 끝난다.

## 토큰 갱신

`ensure_access(connection)` 이 모든 공급자 호출 앞에서 돈다. `atomic` 안에서 줄을 `select_for_update` 로 다시 읽고, 접근 토큰이 아직 유효하면(만료 60초 전까지) 그대로 쓴다 — 동시에 둘이 와도 공급자 호출은 한 번. 아니면 갱신해 접근 토큰·만료를 쓴다. Microsoft 가 새 갱신 토큰을 주면 같은 트랜잭션에 저장한다. 잠금 상한은 전송기 한도. 오류는 전이를 커밋한 뒤 올린다.

## 오류 가름

| 신호 | 처리 |
|---|---|
| 토큰 끝점 `invalid_grant`·`AADSTS65001`·`consent_required`(Graph 동의 철회), 범위 빠짐(토큰 범위 < 요구), Graph 403 중 동의·범위 코드(`ErrorAccessDenied`·`Authorization_RequestDenied`·`ErrorInsufficientPermissions`), Gmail 403 `domainPolicy` | `mark_invalid` → `NotPermitted`(`mailbox_reconnect_needed`) |
| 보내기에서 요청을 보낸 뒤 시간 초과·연결 끊김 | 효과 미상 `unknown`(Outbox 는 다시 보내지 않음, core 「외부 효과」) — 앱이 `find_sent` 로 판정 |
| 401(Gmail 은 범위 모자람도 401) | 갱신을 한 번 강제하고 같은 호출 다시. 강제 갱신이 성공한 뒤에도 401 이면 `mark_invalid`(이유 `unauthorized`) |
| 403 `rateLimitExceeded`·`userRateLimitExceeded`, 429, 5xx, 시간 초과 | `Transient`(`Retry-After` 실음), 상태 그대로. 보내기는 요청 전 실패만 |
| 그 밖 4xx(Graph 403 의 그 밖 코드 — 예: `ErrorSendAsDenied` — 포함) | `Rejected`(`mailbox_bad_request`), 상태 그대로 |

`needs_reconnect` 의 `reason`(`reason_at` 과 함께 줄에 남는다): `invalid_grant`·`consent_required`·`AADSTS65001`(토큰 끝점 오류 코드 그대로, Microsoft `error_codes` 에 65001 이 있으면 `AADSTS65001`)·`scope_missing`·`forbidden`(Graph 403 의 동의·범위 코드)·`domain_policy`(Gmail 403 `domainPolicy`)·`unauthorized`(강제 갱신 뒤에도 401). Google 오류 코드는 `error.errors[0].reason`(없으면 `status`)이다. 전이는 `mark_invalid` 한 번이고 감사 `mailbox.invalidated` 와 신호 `mailbox.connection.invalidated`(spec/events.md)가 따른다 — 잠금 뒤 이미 무효인 줄을 본 쪽은 전이도 신호도 내지 않는다.

`needs_reconnect`·`disconnected` 줄의 공급자 호출은 나가지 않고 `NotPermitted`(`mailbox_reconnect_needed`·`mailbox_disconnected`).

## 공급자 API 감쌈

`MailboxClient` 한 곳이 공급자를 부른다(AST 시험이 지킨다).

| 함수 | 공급자 호출 |
|---|---|
| `send_mime(conn, mime, reply_to=None)` | Gmail `users.messages.send`(raw) / Graph `sendMail`(MIME Base64, `text/plain`, 202), `reply_to`(받은 메시지의 Graph id)가 있으면 Graph `messages/{id}/reply`(MIME, 202 — `Mail.Send` 만 있으면 되고 `Mail.Read` 는 필요 없다). Gmail 은 답장 끝점이 없고 MIME 의 `In-Reply-To` 로 이어지므로 `reply_to` 를 쓰지 않는다. Graph 는 보낸 메일 id 를 주지 않아 `None`. 없는 `reply_to` 는 공급자 404 → `Rejected`(`mailbox_bad_request`). 응답을 잃으면 `NeedsHuman`(`mailbox_send_unknown`) |
| `list_folders(conn)` | ① 종류: Graph v1.0 잘 알려진 폴더 이름 여섯(`inbox`·`sentitems`·`drafts`·`junkemail`·`deleteditems`·`archive`)을 하나씩 `GET me/mailFolders/<이름>?$select=id` 로 찾아 돌아온 id 와 같은 폴더에 그 이름을 `kind` 로 붙인다. 표시 이름으로는 가르지 않는다(번역돼도 같다). 404 `ErrorItemNotFound` 는 그 종류의 폴더가 없다는 뜻이라 건너뛰고(`kind` 가 그 종류인 폴더 없음), 그 밖의 오류는 「오류 가름」 표대로 올린다. ② 목록: `me/mailFolders` 를 `@odata.nextLink` 끝까지, 그리고 `childFolderCount > 0` 인 폴더마다 `me/mailFolders/<id>/childFolders` 를 `@odata.nextLink` 끝까지 따라 깊이 우선으로 내려간다(쪽 크기 50, 모든 호출은 같은 사서함 경로의 Graph 주소만 따른다). 호출 수 = 종류 6 + 최상위 1쪽 이상 + 하위가 있는 폴더마다 1쪽 이상. 깊이 10 이면 그 폴더 아래는 읽지 않는다. 모두 1000 개에 닿으면(최상위·한 폴더의 하위가 1000 개를 넘는 경우 포함) 더 담지 않고 그 층의 쪽 이어받기도 멈춘다 — 1000 개를 넘겨 돌려주지 않는다. 같은 `@odata.nextLink` 를 되풀이해 돌려주는 공급자도 그 주소를 두 번째 보는 데서 멈춘다. 내려가지 못했거나 멈춘 층의 부모는 `truncated=True` 로 표시한다(최상위 층이 멈추면 그 층의 마지막 폴더). 오류로 만들지 않는다 — 이미 받은 폴더는 돌려준다. 부모가 앞에 온다 → `Folder(id, name, parent_id, path, kind, truncated)` 목록. Gmail 줄은 그대로 `FeatureUnavailable` |
| `delta(conn, folder, since=None)` → `DeltaPage(items, cursor, truncated, more)`, `ack_delta(conn, folder, cursor)` | Graph 폴더 `messages/delta`. 한 번 부르면 공급자 쪽 끝(deltaLink)까지 모든 쪽을 받아 한 묶음으로 돌려준다(쪽 상한 1000 — 넘으면 거기서 멈추고 `more=True`, `cursor` 에 이어받기 주소를 실어 `ack_delta` 뒤 다음 호출이 이어 받는다. 못 끝낸 묶음의 `ok_at` 은 묶음의 아래 경계로 두어 410 이 나도 앞쪽부터 메운다. 여러 호출로 이어진 묶음이 끝나면 `ok_at` 은 마지막 호출이 아니라 묶음을 연 첫 호출의 시각이다 — 이어받는 `cursor` 는 `<아래 경계>\|~<연 시각>\|<주소>` 꼴로 그 시각을 실어 나르고 `ack_delta` 가 `open_at` 에 적는다. 쪽 크기는 50통, 읽기 응답 한도는 16MB). `items` 는 머리만(`$select` 에 본문 없음 — 공급자 id·`Message-ID`·`conversationId`·보낸 이(주소·표시 이름)·받는 이·`In-Reply-To`·`internetMessageHeaders` 전부(`MessageHead.headers`, 상한 위 표)·시각, 삭제 알림(`@removed`)은 건너뜀). `cursor` 는 앱이 쓰지 않는 한 덩어리 글(묶음이 끝나면 `<묶음을 연 첫 호출 시각>\|<다음 시작점>`)이고 **`ack_delta` 가 쓰기 전까지 `cursors` 는 그대로**라 앱이 처리하다 실패하면 같은 메일을 다시 받는다(최소 한 번). `ack_delta` 는 줄 잠금 안에서 그 폴더 키만 `{link, ok_at}` 로 바꾸고 더 낡은 ack 는 되돌리지 않는다(끊은 줄은 `mailbox_disconnected`). 시작점이 없으면 `since`(앱이 폴더를 고른 시각)부터 — 안 주면 첫 호출 시각을 `cursors[폴더]={since}` 로 적어 두고 그 시각부터(ack 전 실패 뒤 다시 불러도 그 사이 메일을 잃지 않는다), 시작점이 있으면 `since` 는 쓰지 않는다. 시작점이 만료(410 `syncStateNotFound`)면 `max(cursors[폴더].ok_at, 지금−GAP_DAYS)` 부터 `receivedDateTime ge` 로 새 delta 를 열고, `ok_at` 이 그보다 오래면 `truncated=True`. 새로 연 delta 의 410 은 `mailbox_bad_request`. 저장된 시작점 주소는 Graph 출처의 `mailFolders/…/messages/delta` 만 따른다(그 밖은 `mailbox_bad_request`, 접근 토큰은 나가지 않는다) |
| `find_dsn(conn, since)` → `list[DsnReport]` | 받은편지함(`mailFolders/inbox/messages`, `receivedDateTime ge since`, 쪽 상한 없이 끝까지 이어받기)에서 `Content-Type: multipart/report; report-type=delivery-status` 인 메일(목록의 `internetMessageHeaders` 로 가른다)을 골라 원문(`messages/{id}/$value`)을 읽어 원 메일 머리를 뽑는다: `DsnReport(id, received_at, original_message_id, original_in_reply_to, original_to(To+Cc), failed(Final-Recipient))`. 원 메일은 `message/rfc822`(전체) 또는 `text/rfc822-headers`(머리만) 부분에서 읽고, 없거나 너무 커서(`too_large`) 못 읽은 보고는 건너뛴다. 0·1·여럿 모두 받은 시각 오름차순으로 돌려준다. 벡터 `spec/vectors/mailbox/dsn-report.json` |
| `find_sent(conn, *, to, in_reply_to=None, conversation_id=None, window)` → `list[MessageHead]` | 보낸편지함(`mailFolders/sentitems/messages`, `sentDateTime` 이 `window`=(시작, 끝) 안)의 메일 머리를 끝까지 이어받아, 받는 이(To·Cc·Bcc)에 `to`(대소문자 무시)가 있고 준 것이면 `In-Reply-To`·`conversationId` 도 같은 것을 모두 돌려준다(AND, 보낸 시각 오름차순). 0·1·둘 이상 모두 정상이며 몇 통이면 보낸 것인지는 앱이 판정한다 — 효과 미상 뒤 쓴다. `window` 는 시간대가 있는 시각이고 끝 ≥ 시작, `to` 는 비면 안 된다(`invalid_args`). 쪽은 최대 20 개(2000통) |
| `get_message(conn, id)` *(작업자 추정)* | Graph `messages/{id}` → `Message(head, subject, body_type, body)` — `head` 는 `delta` 와 같은 칸(`headers`·`sender_name` 포함) |

읽기 함수(`send_mime` 말고 전부 — `ack_delta` 는 공급자를 안 불러 제외)는 `scopes` 에 `Mail.Read` 가 있는 Microsoft 줄만, 아니면 `FeatureUnavailable`(`mailbox_no_read`, 호출 없음). 그 앞에 줄이 이 테넌트 것인지(`NotFound`)·쓸 수 있는지(`needs_reconnect`·`disconnected` 는 `NotPermitted`)를 본다. 오류는 「오류 가름」 표 그대로(401 강제 갱신·Graph 403(동의·범위 코드는 `forbidden`, 그 밖 코드는 `Rejected`)·429/5xx/시간 초과 `Transient` — 읽기는 다시 해도 되므로 요청을 보낸 뒤 끊겨도 `Transient`).

## 입구 표

| 규칙 | OAuth 콜백(`connect`) | 콜백(`reconnect`·`extend`) | `ensure_access` | 보내기·조회 | 끊기 | 연결 목록 | 관리 명령·admin |
|---|---|---|---|---|---|---|---|
| 테넌트 일치 | `state.tenant` 로만 | 시작 줄 == 요청 테넌트, ⑤ == `state.tenant` | 문맥 줄 | 문맥 줄 | 줄 == 요청 테넌트 | 문맥 테넌트 줄만 | 명령 `--tenant`→`with_tenant`, admin 은 문맥 테넌트 줄만(문맥이 없으면 빈 목록, `unscoped(.none())`) |
| state 결속 | 서명·1회·세션·사람·권한 | 같음 | — | — | `mailbox.manage` | `mailbox.read` | — |
| 계정 유일·같은 계정 | 키 유일(`account_taken`)·`already_connected` | `account_mismatch` | — | — | 키 null | 쓰기 없음(읽기만) | 쓰기 없음(admin 은 보기 전용 + `disconnect` 액션) |
| 토큰 봉인 | `EncryptedField` | 같음 | 갱신 토큰도 | 로그·오류·감사·Outbox payload 에 토큰·secret·공급자 오류 본문 없음 | 지움 | 토큰·`cursors`·`live_account_key` 안 나감 | admin `secret` 칸·`cursors`·`live_account_key` 제외, 명령은 안 찍음 |
| 갱신 잠금 | —(새 줄) | 줄 잠금 | 잠금 안 다시 읽기 | `ensure_access` 경유 | — | — | `poll` 도 경유 |
| 오류 가름 | 교환 실패 → 이유 | 같음 | `invalid_grant` 등 → 전이 | 위 표 | 철회 실패는 무시 | — | `poll` 도 위 표 |
| 돌아오는 질의 | state 줄의 뜻만, 줄 id 는 만든 줄(성공)·없음(`account_taken` 등) | state 줄의 뜻·시작한 줄 id(확인 뒤) | — | — | — | — | — |

## 시험 이음매·검토 환경

- 시험: core `FakeNetwork` 위의 `mailbox.testing.FakeProviders`(가짜 Google·Gmail·Microsoft·Graph)를 `mailbox.outbound.use_network(net)` 으로 꽂는다(`auth` 것은 안 씀). 벡터 `spec/vectors/mailbox/recorded/`(§6.5 꼴, 정본) — 같은 파일을 휠에 싣는 사본 `sandcorp_kit/mailbox/recorded/`(`mailbox.testing.RECORDED`, `fake-server --recorded` 기본값)이 있고 둘이 같은지 `test_mailbox_recorded.py` 가 본다. 납품 묶음은 휠의 사본을 쓴다(따로 복사하지 않는다). 위치 `django/tests/mailbox/`, 실계정 시험 없음.
- 실행 중: `ENDPOINTS` 로 공급자 주소를 가짜 서버(`fake-server`)로 돌린다. `fake-*` 는 서버의 제어 끝점을 부른다. 앱의 `OUTBOUND["ALLOW"]` 에도 더한다. 가짜 authorize(동의 화면)에서 고르는 길 다섯: 연결(허용)·거부(`cancelled`)·범위 일부(`scope_missing`)·다른 테넌트에 이미 연결된 계정(`account_taken`)·관리자 동의 필요(`AADSTS65001` → `admin_consent_required`).
- `FakeServer.handle(method, target, headers, body)` 는 소켓 없이 답을 만든다(시험은 이것을 `FakeNetwork` 에 꽂고, `serve()` 가 `ThreadingHTTPServer` 로 감싼다). 공급자 응답은 `recorded/` 고정본을 그대로 돌려주고(`me/mailFolders` 는 최상위만, 하위는 `…/childFolders`, 잘 알려진 이름은 `…/mailFolders/<이름>` 으로 — 없으면 `folder-not-found` 404), Graph 의 `@odata.nextLink`·`@odata.deltaLink` 는 서버 자신의 `<서버>/graph/…` 주소로 고쳐 쓴다(저장된 시작점 주소가 `ENDPOINTS` 기준과 맞아야 따라간다).
- 데모(`demo_seed`): 한빛 줄(Microsoft)과 둘째 테넌트 `dasom` 의 줄(가짜 서버의 `TAKEN` 계정) — 그 계정을 한빛이 연결하려 하면 `account_taken` 을 볼 수 있다. 예제 설정은 `KIT_MAILBOX_FAKE_SERVER`(비어 있으면 `fake` 어댑터, `DEMO_MODE` 묶음은 항상 `fake`)가 있으면 `http` 어댑터와 `ENDPOINTS`·`OUTBOUND` 를 그 서버로 맞춘다.
- 운영 줄: `kit_mailbox.E003` 이 `ENDPOINTS` 변경을 기동에서 막는다. 검토 키(`*_CLIENT_ID`·`*_CLIENT_SECRET`)는 시험·데모 값(가짜)만.

## 시험

- state 맞음·틀림·다른 세션·다른 테넌트·재사용·기한, 실패 이유 여섯, 다른 테넌트 줄 거부.
- 계정 유일(다른 테넌트 거부·해제 줄 허용), 다시 연결·늘리기(같은 계정 토큰 갱신·다른 계정 거부·범위 모자람).
- 갱신 경합(동시 둘 → 공급자 호출 한 번, 새 갱신 토큰 같은 트랜잭션), 오류 가름 표 줄마다(전이·신호 한 번).
- delta 시작 없음·만료(7일 메움·`truncated`), DSN·보낸편지함 찾기(0·1·둘 이상), `mailbox_no_read`.
- `ENDPOINTS` 를 바꾸고 `DEBUG`·`DEMO_MODE`·`ALLOW_FAKE`·`TESTING` 모두 끄면 `E003`(`tests/mailbox/test_mailbox_endpoints.py`), `E001`·`E002`(반쪽 쌍)·`W001`(쌍 없음, 경고)·미설정 공급자 연결 시작은 `mailbox_not_configured`(`tests/mailbox/test_mailbox_endpoints.py`). 토큰이 로그·감사·오류·`repr` 에 없음. 입구 표 칸마다 시험(`test_mailbox_entrances.py` 의 `ENTRANCES`가 칸 → 시험 이름, 그 시험이 있는지도 검사). 공급자 호출은 `MailboxClient` 만(AST). 가짜 서버 다섯 길·제어 끝점·`fake-*` 명령(`test_mailbox_fake_server.py`), 검토 환경 한 바퀴(`example/tests/test_mailbox_review_round.py`: 연결→보내기→다른 학원의 같은 계정 거부→철회→다시 연결→늘리기→`fake-put`·`poll`→`fake-gap`→끊기).

- 폴더: 번역된 표시 이름의 녹화에서도 종류는 id 로만 붙음·하위 폴더 경로와 순서·없는 종류·쪽 이어받기·깊이·개수 한도(한 층이 넘칠 때·정확히 한도일 때)·같은 `nextLink` 되풀이·404 아닌 오류 전파·Gmail `FeatureUnavailable`(`test_mailbox_folders.py`). 머리(`test_mailbox_headers.py`): `delta`·`get_message` 가 `Auto-Submitted`·`Delivered-To`·`References` 와 표시 이름을 읽음·순서·중복 유지·녹화본 한 통을 머리마다·상한에서 잘림과 표시·50통 쪽이 읽기 한도 안, `fake-put --header`·`--sender-name`(`test_mailbox_fake_server.py`). 돌아오는 질의: 뜻마다 성공·실패, 다른 테넌트 줄 id 안 보임(`test_mailbox_return.py`). 패키지 안 녹화본(`test_mailbox_recorded.py`, `example/tests/test_mailbox_fake_server_boot.py`).

## 실계정 미확인

공급자는 가짜 서버·녹화본으로만 시험했다. 아래는 문서로만 근거가 있고 실계정으로 확인하지 못했다.

- 잘 알려진 폴더 조회가 없는 폴더에서 404 `ErrorItemNotFound` 를 주는지(녹화 `folder-not-found.json` 은 문서 모양을 따랐다). 다른 코드면 오류로 올라온다.
- `childFolders` 의 `@odata.nextLink` 모양과 `childFolderCount` 가 숨김 폴더·검색 폴더를 어떻게 세는지.
- `archive` 가 사서함마다 있는지(없으면 위 404 로 건너뛴다)와 `$select=id` 만으로 잘 알려진 폴더가 id 를 주는지.
- 메시지 `delta` 쪽(`$select=…internetMessageHeaders`)이 실제로 머리 전부를 싣는지(없이 오면 `headers` 는 빈 값 — 보내기·받는 이만으로 거르던 때와 같다)와 `from.emailAddress.name` 이 보낸 이의 표시 이름으로 오는지, 한 통의 머리가 64KB 를 넘는 일이 실제로 있는지.
- 최상위 폴더의 `parentFolderId` 가 사서함 뿌리 id 로 오는지(녹화는 그렇게 온다).

## 범위 밖

푸시(웹훅 구독), Gmail 받기 전부(`gmail.readonly`·CASA), 개인 Microsoft 계정, 공유·위임 사서함, 앱 전용 권한, 메일함 쓰기(이동·삭제·읽음).

## 후속 후보

- OAuth state 서명·기록을 slack 과 공용화.
- `ensure_access` 는 `atomic(durable=True)`(바깥 트랜잭션 안 호출 거부).
- `live_account_key` 유일 위반 `IntegrityError` → `account_taken`.
- 콜백 ⑤ 에서 `disconnected` 줄은 지금 `state_mismatch` 로 끝난다(토큰을 쓰지 않는 최소 막기). 전용 이유 `mailbox_not_allowed` 로 가르는 것은 후보.
- 강제 갱신은 401 받은 접근 토큰이 줄의 것과 같을 때만.
