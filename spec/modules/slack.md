# slack — Slack 연결·카드 (M18, `kit_slack`)

테넌트가 Slack 워크스페이스를 연결하면 앱이 채널에 카드를 올리고 단추 눌림을 받아 처리한다. 모듈은 설치·서명 검사·테넌트 결정·사람 잇기·카드 게시와 다시 그리기·토큰 무효 표시만 한다. 카드 모양과 단추 뜻은 앱 몫. 새 이벤트는 없다.

Django 앱 `sandcorp_kit.slack`(extras `[slack]` httpx). 의존: core·audit·perm·privacy.

## 설정

```python
SANDCORP_KIT = {
    "SLOTS": {"slack.api": "http"},   # 시험·데모 "fake"
    "ADAPTERS": {"slack.api": {"http": {"default": {"ID": "<Slack 앱 id>",
        "OPTIONS": {"CLIENT_ID": "…", "CLIENT_SECRET": "…",
                    "API_BASE": "https://slack.com"}}}}},   # API_BASE 는 선택 — 기본 이 값
    "SLACK": {
        "SIGNING_SECRET": "…",
        "REDIRECT_URI": "https://<호스트>/kit/slack/oauth/callback/",
        "RETURN_URL": "/settings/slack",  # core 「리다이렉트 대상」
        "SCOPES": ["chat:write", "users:read", "users:read.email", "channels:read"],
        "STALE_AFTER": "2h",
        "CARD_EXPIRES_AFTER": "2h",          # 선택 — 없으면 알림은 만료 없음
        "TEXTS": {"NO_ACCOUNT": "…"},        # 선택 — 아래 표의 열쇠만
    },
}
```

**`TEXTS`** — kit 가 사람에게 보이는 글. 모듈 상수를 바꿔치지 않고 이 설정으로 바꾼다(없거나 공백뿐인 값이면 기본 글).

| 열쇠 | 쓰이는 곳 | 기본 글 |
|---|---|---|
| `NO_ACCOUNT` | 사람 잇기 거부(`wrong_team`·`no_member`·`ambiguous`) | 연결된 계정이 없습니다. |
| `GUEST` | 사람 잇기 거부 `guest` | 게스트 계정으로는 이 단추를 쓸 수 없습니다. |
| `STALE` | `STALE_AFTER` 를 넘긴 카드 | 오래된 카드입니다. 웹에서 여세요. |
| `FAILED` | 앱 처리기가 빈 글로 거부 | 처리하지 못했습니다. |
| `DISCONNECTED` | 끊긴 team 에서 눌린 단추 | 연결이 끊겼습니다. 웹에서 Slack 을 다시 연결해 주세요. |

`CARD_EXPIRES_AFTER` 는 `STALE_AFTER` 와 같은 `<정수><s|m|h|d>`(0 불가, 틀리면 `KitConfigError`). 쓰임은 아래 「알림 만료」.

`kit_slack.E001` `SLACK` 필수 설정(`SIGNING_SECRET`·`REDIRECT_URI`) 빠짐, `E002` http 계정 `OPTIONS` 에 `CLIENT_ID`·`CLIENT_SECRET` 없음(이 둘은 계정 옵션 **한 자리**에만 둔다 — `SLACK` 쪽에는 두지 않는다. 슬롯 점검은 `SLOTS["slack.api"]` 에 적은 설치만 본다), `E003` http 계정 `OPTIONS.API_BASE` 가 뿌리 주소가 아님, `E004` `TEXTS` 가 틀림(매핑이 아님·표에 없는 열쇠·글이 아니거나 비었거나 공백뿐인 값 — 앞뒤 공백을 떼고 본다), `E005` `CARD_EXPIRES_AFTER` 가 틀림. 비밀(봇 토큰·signing secret·client secret)은 설정·봉인 필드로만 두고 로그·오류·감사 줄·Outbox payload·admin 에 쓰지 않는다.

## 데이터 모델

| 모델 | 칸 |
|---|---|
| `SlackInstallation`(`tenant` FK, TenantScoped 아님) | `team_id`·`team_name`(`oauth.v2.access` 의 `team.name`, 없으면 빈 글 — 기존 줄은 비어 있고 재설치 때 채워진다)·`bot_token`(`EncryptedField`, 필드 공개 `secret`)·`bot_user_id`·`installed_by`(user id)·`installed_at`·`status`·`reconnect_reason`·`reconnect_needed_at`·`disconnected_at`·`live_team_id`·`live_tenant_id`(해제 전 team·테넌트, 해제하면 null — 각각 유일) |
| `SlackInstallState`(TenantScoped 아님) | `nonce`(유일)·`tenant`·`started_by`·`expires_at`(10분)·`used_at` |
| `SlackCard`(TenantScoped) | `installation`·`target_kind`·`target_id`·`channel`·`ts`(게시 전 null, (설치, 채널, ts) 유일)·`posted_at`·`last_state`·`draw_seq`·`drawn_seq`·`expired_at`(만료로 버린 시각, 아니면 null) |

`status` 전이표(M0.2 ②, 벡터 `spec/vectors/slack/transitions.json`): `connected`·`needs_reconnect`·`disconnected`. 간선 `mark_invalid`(connected → needs_reconnect, `reconnect_reason`·`reconnect_needed_at` 을 쓴다)·`reconnect`(needs_reconnect → connected, 새 토큰을 받고 두 칸을 비운다)·`disconnect`({connected, needs_reconnect} → disconnected, 토큰을 지운다). `needs_reconnect` 는 사람이 다시 연결하기를 기다리는 열린 상태라 `live_team_id`·`live_tenant_id` 가 남는다 — 그 team 은 다른 테넌트가 못 가져가고, 이 테넌트는 다른 team 을 연결하지 못한다(`already_connected`). `reconnect_reason` 은 `invalid_auth`·`app_uninstalled`·`tokens_revoked` 중 하나다. 끝 상태에서 나가는 간선은 없다 — 해제한 team 의 새 연결은 새 줄(해제 줄은 옛 카드용으로 남고 안 되살린다), connected 의 재설치는 토큰만 바꾼다. **테넌트당 `disconnected` 아닌 설치는 하나**다 — 다른 team 은 먼저 `disconnect`.

## 설치(OAuth v2)

1. `POST /kit/slack/install/`(스코프 `slack.manage`, 세션 CSRF, 사람 사용자만) — `SlackInstallState`(10분)를 쓰고 `{"authorize_url"}` 을 준다. `state` = `<nonce>.<서명>` — 서명은 `HMAC(nonce:테넌트:시작한 사람)` 이라 줄을 바꿔 쓰면 맞지 않는다.
2. `GET /kit/slack/oauth/callback/?code&state&error`(CSRF 없음) — 테넌트는 state 줄에서만(요청 헤더·호스트는 보지 않는다). 순서: ① `error=access_denied` → `cancelled`(state 는 쓰지 않은 채 둔다) ② state 서명·존재·기한·`used_at`·세션 주체가 시작한 사람(`kind=user`, `via=web`)이고 그 테넌트의 활성 멤버로서 아직 `slack.manage` → 모두 맞은 뒤 `used_at` 조건부 UPDATE(1회, 이긴 쪽만 계속). 하나라도 틀리면 `state_mismatch`, 이때 줄은 쓰지 않는다 — 남이 state 를 훔쳐 와도 시작한 사람의 설치가 막히지 않는다. 그 밖의 `error` 값·`code` 없음 → `slack_error`(state 는 쓴 것) ③ `oauth.v2.access` 교환(어댑터) → Slack `ok:false`·일시 오류는 `slack_error` ④ team 이 다른 테넌트에 `disconnected` 아닌 줄로 있으면 `team_taken`, 이 테넌트에 다른 team 의 그런 줄이 있으면 `already_connected`(둘 다 보안 기록 `slack.install`) ⑤ 설치 줄을 쓴다(감사 `slack.installed`). `team.name` 도 함께 쓴다(재설치 때 새 값으로 바꾸고, 안 주면 있던 이름을 지우지 않는다). 같은 team 을 이 테넌트가 이미 연결 중이면 토큰만 바꾸고, `needs_reconnect` 이면 **같은 줄을 `reconnect`** 한다(새 줄이 아니다 — 카드·채널 설정이 그대로 이어진다, 감사 `slack.reconnected`). team 이 다른 테넌트의 `needs_reconnect` 줄에 있으면 `team_taken`, 이 테넌트의 `needs_reconnect` 줄이 다른 team 이면 `already_connected` — 먼저 `disconnect` 한다.
3. 끝은 늘 302 `RETURN_URL?slack=connected|error&reason=<cancelled|state_mismatch|slack_error|team_taken|already_connected>`(`RETURN_URL` 은 `safe_next` 를 거친 같은 사이트 경로, 틀리면 `/`). state 거부의 까닭은 보안 기록 `slack.install_state` 의 `meta.reason`(`unknown`·`bad_signature`·`used`·`expired`·`wrong_user`·`not_a_member`·`scope_lost`)에만 있고 화면에는 `state_mismatch` 하나다.
4. `POST /kit/slack/disconnect/`·서비스 `disconnect`(스코프 `slack.manage`, 문맥 테넌트의 `connected`·`needs_reconnect` 설치) — `→ disconnected`: 토큰을 지우고 `live_team_id`·`live_tenant_id` 를 비우고 `disconnected_at` 을 쓴다. 줄과 카드는 남는다. 연결된 설치가 없으면 404 `slack_not_connected`. 감사 `slack.disconnected`. **토큰은 끊기가 커밋된 뒤 Slack `auth.revoke` 로 폐기한다** — 서비스 `disconnect` 가 행을 잠근 채 그 줄의 토큰을 읽어 두고(재설치로 토큰이 바뀌어도 잠근 줄의 것을 폐기한다) 줄을 지운 뒤 `transaction.on_commit(…, robust=True)` 에 폐기를 걸어 둔다. 한 길이라 HTTP·admin·앱 호출·관리 명령 **모든 입구가 같고**, 바깥 트랜잭션(`ATOMIC_REQUESTS`·앱의 `atomic`)이 롤백되면 콜백은 버려져 **토큰도 줄도 그대로**다(되살릴 수 없는 폐기가 먼저 나가지 않는다). 폐기가 실패해도(일시 오류·이미 무효·설정 오류) 끊기는 이미 끝났고, 결과는 별도 감사 `slack.token_revoked`(`meta`: `team_id`·`revoke`=`ok`|`failed`·실패 갈래 `revoke_error`=키트 오류 코드, 그 밖의 예외(앱 어댑터 버그 등)는 예외 클래스 이름 — 메시지·토큰 없이. 끊은 사람의 주체)에 남기며 운영 로그에 경고 한 줄을 쓴다. 감사 `slack.disconnected` 의 `meta.revoke` 는 폐기를 **걸었는지**만 말한다(`scheduled`·`skipped`). `needs_reconnect` 줄은 토큰이 이미 무효라 걸지 않는다(`skipped`). 폐기 호출은 설치를 `needs_reconnect` 로 표시하지 않는다(어차피 끊는 중이다). 선택의 까닭: 「안 쓴 트랜잭션에서만 허용」(`in_atomic_block` 거부)이 아니라 `on_commit` 인 것은 `ATOMIC_REQUESTS` 앱의 HTTP 입구를 깨지 않기 위해서다. 커밋 직후 프로세스가 죽으면 폐기가 안 나갈 수 있다 — 그 줄은 이미 토큰이 비어 있어 키트는 더 쓰지 않으니 Slack 앱 설정에서 다시 폐기할 수 있다.

비밀(봇 토큰·승인 코드·state·서명 키)은 감사·보안 기록·오류 글에 싣지 않는다. 콜백은 비원자 요청이다(Slack 호출을 DB 트랜잭션 안에 두지 않는다) — 교환이 실패해도 쓴 state 는 남는다.

## 받기

`POST /kit/slack/interactivity/`(CSRF 없음). 본문 `payload=<JSON>`. `type` 이 `block_actions` 가 아니면 200 무시.

1. 헤더 `X-Slack-Request-Timestamp`·`X-Slack-Signature` 없음·모양 틀림 → 400. `|지금−ts| > 300초` → 401 `signature_expired`. `v0=hex(HMAC-SHA256(SIGNING_SECRET, "v0:<ts>:<원본 본문>"))` 을 상수 시간으로 비교, 다르면 401 `invalid_signature`. 모두 보안 기록 `slack.signature`.
2. 테넌트는 **서명된 본문의 `team.id` 가 가리키는 연결된 설치 줄**로만 정한다(호스트·쿼리·`X-Tenant` 는 보지 않는다). 그런 줄이 없으면 200 + 보안 기록 `slack.unknown_team`(`meta.reason` 은 그 team 의 해제된 줄이 있으면 `disconnected`, 아니면 `no_installation`), 처리기 일은 없다. **끊긴 team 의 단추**(해제 줄이 있고 유효한 `response_url` 이 있을 때)는 그 줄의 테넌트로 Outbox `slack.reply`(키 `slack:<team_id>:<trigger_id>` — 재전송에도 답은 한 번)를 쌓아 `TEXTS.DISCONNECTED` 를 눌린 사람에게만 보이는 글(`response_url`, 토큰 없이)로 보낸다. 해제 줄이 없으면(모르는 team) 답하지 않는다. 서명·team 이 정해지기 전의 보안 기록(`slack.signature`·`slack.unknown_team`)은 **테넌트 없이**(null) 남긴다 — 위조된 `X-Tenant` 의 테넌트에 기록이 쌓이지 않는다.
3. Outbox `slack.interaction` 을 쌓고 200 을 빈 본문으로 준다(호출 없이 3초 안). 멱등 키 `slack:<team_id>:<trigger_id>` — 같은 요청이 다시 와도 행 하나. payload 에는 `team_id`·`user`·`channel.id`·`message.ts`·`action_id`·`trigger_id` 와, 아래 검사를 통과한 `response_url` 만 옮긴다(`token` 은 버린다). **`response_url` 은 `https://hooks.slack.com/…`(포트 443, 사용자 정보·공백·역슬래시 없음, 경로 있음)만 받는다** — 서명된 본문이라도 앱 밖 주소로 요청을 보내는 길(열린 요청)이 되지 않게, 모양이 다르면 그 칸만 버리고 눌림은 그대로 처리한다. 같은 검사를 어댑터가 보내기 직전에 한 번 더 하고, 전송기의 출처 허용도 `hooks.slack.com` 하나다.

처리기(Outbox `slack.interaction`, 테넌트 문맥 안 — 먼저 행의 `team_id` 의 연결된 설치가 그 테넌트의 것인지 다시 찾고 아니면 `NotFound` 로 `dead`): ① **사람 잇기** ② `(설치, channel.id, ts)` 로 `SlackCard` 를 찾는다(없으면 거부, 단추 `value` 불신) ③ `posted_at` 이 `STALE_AFTER` 보다 오래되면 「웹에서 여세요」 ephemeral ④ `action_id`(`<접두사>:<동작>`)의 접두사로 처리기를 찾아 부른다 ⑤ 돌려준 상태로 감사 `slack.action`(행위자는 이어 준 멤버 — 처리기가 남기는 감사도 같다)을 쓰고 카드를 다시 그린다 — **처리기·감사·다시 그리기 줄 쌓기는 한 트랜잭션**이라 뒤 단계가 예상 밖 예외로 실패하면 처리기 효과도 함께 되돌아가고, 재시도가 앱의 DB 효과·Outbox 로 쌓은 효과를 두 번 내지 않는다(Slack 을 부르는 그리기는 커밋 뒤 Outbox `slack.card.draw` 줄이 한다). 앱 처리기가 `NotPermitted`·`Rejected`·`Conflict` 를 올리면 그 글을 ephemeral 로, `Transient` 는 Outbox 재시도(8번째 `dead`). 처리기가 거부 없이 본인 답을 남기거나 「바뀐 것 없음」을 알리려면 문자열 대신 `CardResult` 를 돌려준다(아래 「처리기 등록·카드」).

**본인에게만 보이는 답**(`chat.postEphemeral`, 눌린 채널·누른 사람 — 채널 글은 건드리지 않는다): 사람 잇기 거부(아래 「사람 잇기」)·오래된 카드(③, `TEXTS.STALE`)·앱 처리기의 거부 글(비었으면 `TEXTS.FAILED`, 300자까지). 처리기가 `CardResult.reply` 로 남긴 글과 끊긴 team 의 글은 위와 달리 Outbox `slack.reply` 줄을 거친다(`response_url` 로, 없으면 `chat.postEphemeral`) — 본인에게만 보이는 글이라 `lookup` 이 `NOT_FOUND` 를 줘 재시도가 한 번 더 보낼 수 있고, `Transient` 는 재시도·`Rejected`(`response_url` 만료 등)는 `dead` 로 끝난다. 거부마다 처리기는 0회다. 앱 처리기가 거부로 끝나면 그 처리기가 쓰다 만 것은 되돌린다(처리기 호출만 savepoint) — 감사 `slack.action` 도 카드 다시 그리기도 없다. **글을 못 올려도**(채널·사용자 오류·일시 오류) 행은 `done` 으로 끝난다 — 재시도하면 앱 처리기를 한 번 더 부르게 되므로 삼키고 운영 로그에만 오류 갈래 이름을 남긴다. `STALE_AFTER` 는 `<정수><s|m|h|d>`(기본 `2h`), 틀리면 `KitConfigError`. 사람 잇기가 ③ 보다 먼저라 안 이어진 사람은 카드 나이로 계정 유무를 가를 수 없다.

## 사람 잇기

모두 맞을 때만 잇는다. 아니면 거부 + ephemeral + 보안 기록 `slack.link_denied`(`meta.reason`).

| 조건 | 거부 `reason` |
|---|---|
| 본문 `user.team_id` = 설치 `team_id` | `wrong_team` |
| `users.info`(봇 토큰)의 `is_restricted`·`is_ultra_restricted` 둘 다 거짓, `deleted`·`is_bot` 아님 | `guest` |
| 그 메일(대소문자 무시)이 그 테넌트 활성 `Membership` 의 사용자(`get_user_model()`, `get_email_field_name()` 칸·`is_active`) **딱 한 명**과 같다 | `no_member`(없음·메일 비공개)·`ambiguous`(둘 이상) |

보이는 글은 `guest`(`TEXTS.GUEST`)만 따로, 나머지(`wrong_team`·`no_member`·`ambiguous`)는 `TEXTS.NO_ACCOUNT` 하나다 — 메일이 이 테넌트에 있는지·몇 명인지 새지 않는다(`guest` 는 메일을 찾기 전에 정해진다). 벡터 `slack/link-denied.json`. 메일은 저장·기록하지 않는다. 이어지면 `Principal(kind="user", via="api")` 에 `membership_scopes(membership.id)` 로 스코프를 채우고 `user_id`·`tenant_id`·`membership_id` 를 넣어 처리기에 준다(스코프 검사는 앱 몫).

## 처리기 등록·카드

```python
slack.register_card_kind("order", prefix="order", handle=fn, render=fn)   # 앱 ready, Registry `slack.card_kinds`
# handle(ctx) -> str | CardResult   ctx = (tenant, membership, principal, target_kind, target_id, action)
# render(tenant, target_id) -> CardView(state, text, blocks)   # 지금 상태를 읽는다
# handle 은 DB 만 쓴다 — 외부 효과(Slack·HTTP)는 같은 트랜잭션에서 Outbox 줄로 쌓거나 멱등이어야 한다
slack.post_card(principal, kind, target_id, channel, expires_after=None)   # 호출자 트랜잭션에 SlackCard + Outbox → SlackCard
slack.redraw(kind, target_id)                          # 상태가 바뀌면 앱이 부른다 → 다시 그리기를 쌓은 카드 수
```

- **`handle` 의 반환 갈래**(문자열만 돌려주면 지금과 같다 — 감사 + 다시 그리기, 본인 답 없음):

  | 돌려주는 것 | 감사 `slack.action` 의 `state` | 다시 그리기 | 본인 답 |
  |---|---|---|---|
  | `"approved"`(문자열) | 그 문자열 | 한다 | 없음 |
  | `CardResult(state="approved", reply="…")` | `state` | 한다 | `reply` 가 비지 않으면 Outbox `slack.reply` |
  | `CardResult(state=None, reply="…")` / `UNCHANGED`(= `CardResult()`) | 카드의 지금 `last_state` | **안 한다**(`chat.update` 0회) | `reply` 가 있으면 |
  | `None`(아무것도 안 돌려줌) | `None` | 한다(옛 처리기 계약 그대로) | 없음 |

  `reply` 는 처리기·감사·다시 그리기 줄과 **한 트랜잭션**의 Outbox 줄이라 커밋된 뒤 한 번 나가고 롤백되면 줄도 없다 — `Rejected` 를 올릴 때와 달리 처리기 효과가 되돌아가지 않는다(3000자까지). 눌린 `response_url` 이 있으면 그것으로, 없으면 `chat.postEphemeral`. url 단추처럼 눌려도 바뀌는 것이 없는 단추는 `UNCHANGED` 로 불필요한 `chat.update` 를 막는다. **「바뀐 것 없음」은 `CardResult` 를 돌려주며 `state` 를 비웠을 때만**이다 — 값을 안 돌려준 `None` 은 옛 계약대로 다시 그린다. 본인 답을 쌓은 뒤 감사·다시 그리기가 실패하거나 앱 거부(`NotPermitted`·`Rejected`·`Conflict`)가 오면 같은 트랜잭션이라 `slack.reply` 줄도 `slack.card.draw` 줄도 처리기 효과도 남지 않고, 거부 때는 거부 글만 눌린 사람에게 간다.
- **`handle` 계약**: `handle` 은 DB 만 쓴다. 처리기·감사·다시 그리기 줄 쌓기가 한 트랜잭션이라 뒤 단계가 실패하면 DB 효과와 Outbox 줄은 함께 되돌아가 재시도에서 한 번만 나간다. 그러나 트랜잭션 롤백은 외부 호출(Slack·다른 HTTP)을 되돌리지 못하니, 외부 효과는 같은 트랜잭션에서 Outbox 줄로 쌓거나(커밋된 뒤 한 번 나간다) 멱등으로 만든다. `handle` 안에서 직접 부르면 재시도 때 두 번 나갈 수 있다.
- `post_card`·`redraw`·`refresh_channels` 는 그 테넌트의 `connected` 설치 하나로 한다(없으면 404 `slack_not_connected`). 주체가 다른 테넌트에서 온 것이면 `slack_tenant`(403). `post_card` 의 스코프 검사는 앱 몫이다(`principal` 은 테넌트 확인에만 쓴다). 등록하지 않은 카드 종류는 설정 오류, 빈 채널은 `Rejected`(`slack_channel`).
- 게시: `post_card` 가 `SlackCard`(`ts` 없음)와 Outbox `slack.card.post`(키 `slack.post:<card id>`, payload `{card_id}` — 만료가 있으면 `expires_at` 도)를 한 트랜잭션에 쓴다. 워커는 **그때의** `render` 로 `chat.postMessage` 한 뒤 `ts`·`posted_at`·`last_state` 와 Slack 이 답한 `channel` 을 쓴다. 이미 `ts` 가 있으면 다시 올리지 않고 끝낸다. `lookup` 은 `ts` 가 있거나 만료로 버렸으면 `DONE`, 아니면 `NOT_FOUND` — Slack 에 멱등 키가 없어 게시 뒤 저장 전에 죽으면 한 번 더 오를 수 있다. 재시도 표: `Transient`(`ratelimited`·5xx·시간 초과)는 Outbox 간격표로 다시, **8번째 실패에 `dead`**. `Rejected`(`channel_not_found`·`not_in_channel`·`is_archived` = `slack_channel`)는 **곧바로 `dead`** 이고 카드 줄은 `ts` 없이 남는다. 설치가 연결 상태가 아니면 Slack 을 부르지 않고 `NotFound`(`slack_not_connected`)로 `dead`.
- **알림 만료**: `post_card` 는 쓴 때 + `expires_after`(건별 값) 또는 설정 `CARD_EXPIRES_AFTER` 를 `expires_at` 으로 payload 에 박는다(건별 값이 앞서고, 둘 다 없으면 만료 없음, 0 이하는 설정 오류). 워커는 **Slack 을 부르기 직전마다**(재시도 포함) `지금 ≥ expires_at` 인지 보고, 지났으면 `chat.postMessage` 없이 버린다 — 재시도 간격표에 기대지 않는다. 버린 줄의 갈래: Outbox 는 **`done`**(`dead` 가 아니다)이고 `last_error` 가 `card_expired`, `SlackCard.expired_at` 에 시각, 감사 `slack.card_expired`(`meta`: `kind`·`target_id`·`expires_at`, 이긴 쪽만). 만료된 카드는 `redraw`·`slack.card.draw` 가 건너뛴다. 아직 못 올린 카드에만 적용된다 — 이미 오른 카드는 만료와 무관하다. **만료의 정본은 `SlackCard.expired_at`** 이다 — 만료를 쓴 뒤 워커가 죽어 Outbox 줄이 안 끝났어도 `lookup` 이 `expired_at` 을 보고 `last_error=card_expired` 를 채워 `done` 으로 끝낸다(`ts` 가 있으면 오른 카드라 채우지 않는다). 시험은 `FixedClock.advance` 로 시각을 당긴다.
- 다시 그리기: `redraw(kind, target_id)` 는 연결된 설치의 그 대상 카드마다 `draw_seq` 를 올리고 Outbox `slack.card.draw`(키 `<card id>:<seq>`)를 쌓는다. 처리 때 `seq < drawn_seq` 면 건너뛰고(같으면 다시 그리되 되돌리지 않는다), 아니면 **그때의** `render` 로 `chat.update` 하고 `drawn_seq`·`last_state` 를 쓴다 — 옛 재시도가 새 그림을 덮지 않는다(같은 카드의 두 순번을 두 워커가 겹쳐 잡아도 그리기 직전에 카드 줄을 잠그고 `drawn_seq` 를 다시 읽는다 — `chat.update` 도 그 잠금 안에서 부르므로 같은 카드의 그리기와 처리기의 다시 그리기 예약은 Slack 호출 시간(HTTP 한도)만큼 기다릴 수 있다). 아직 `ts` 가 없는 카드(게시 중)는 `Transient` 로 기다리고, 설치가 연결 상태가 아니면 `slack_not_connected` 로 `dead`. 벡터 `slack/card-delivery.json`.
- 채널 목록: `slack.refresh_channels(principal)`(스코프 `slack.read`) = `users.conversations`(`types=public_channel`, 보관 제외, 봇이 든 채널)를 `next_cursor` 가 빌 때까지 읽는다(쪽 50개 상한 — 넘으면 `Rejected`). 저장 없음. `GET /kit/slack/channels/` → `{"channels": [{"id", "name"}]}`(401·403·404 `slack_not_connected`). 스코프 `slack.manage`·`slack.read` 는 역할이 문자열로 갖는다(등록부 없음).

## 토큰 무효·앱 제거

`SlackClient` 한 곳이 Slack API 를 부른다(메서드가 모두 같은 길 하나 `_call` 로 나간다). 어댑터가 `invalid_auth`·`token_revoked`·`account_inactive`·`not_authed` 를 `NotPermitted`(`code=slack_auth_invalid`)로 올리면 클라이언트가 **오류를 올리기 전에** `service.mark_invalid(설치, "invalid_auth")` 하고 그대로 올린다 — 그 줄은 `dead`(`NotPermitted` 는 재시도하지 않는다). 표시는 한 번에 이기는 조건부 전이(`connected → needs_reconnect`, 감사 `slack.invalidated` — 이긴 쪽만, 그 호출이 쓴 토큰의 판 `installed_at` 이 줄의 현재 판과 같을 때만 — 재연결 직후 늦게 끝난 옛 토큰 호출이 새 연결을 되돌리지 못한다)이고 토큰은 지우지 않는다. 이후 보내기·다시 그리기·사람 잇기는 설치가 연결 상태가 아니라 Slack 을 부르지 않고 `NotFound`(`slack_not_connected`)로 `dead`, 새 `post_card`·`redraw`·`refresh_channels`·서명된 단추도 연결 없음과 같이 거절·무시된다. 채널 설정(카드 줄·채널·설치 줄)은 그대로다. `handle` 계약은 DB 만이지만, 처리기가 Slack 을 불러 이 오류를 올려 처리기 savepoint 와 함께 표시가 되돌려지면 `interaction.process` 가 savepoint 밖에서 다시 표시한다(올릴 글 없음, 행은 `done`). HTTP 채널 목록은 비원자 요청이라 오류 응답에도 표시가 남는다(403 `slack_auth_invalid`).

`POST /kit/slack/events/`(CSRF 없음, 본문 JSON, 서명·5분 창은 interactivity 와 같다 — 보안 기록 `slack.signature`): `type=url_verification` 이면 `challenge` 글을 `text/plain` 200 으로 돌려주고(`challenge` 가 없으면 400), `event_callback` 의 `app_uninstalled`·`tokens.bot` 이 비지 않은 `tokens_revoked`(사용자 토큰 폐기는 무시)는 본문 `team_id` 의 **해제 전** 설치 줄(`connected`·`needs_reconnect`)을 찾아 `mark_invalid`(까닭 `app_uninstalled`·`tokens_revoked`) 한다. 그런 줄이 없으면(해제·모르는 team) 200 + 보안 기록 `slack.unknown_team`. 그 밖의 사건·`type` 은 빈 200. 테넌트는 서명된 본문의 `team_id` 로만 정한다(`X-Tenant` 무시). **재전송 막기**: 같은 사건이 다시 와도 조건부 전이가 0행이라 한 번만 듣고(이미 `needs_reconnect` 인 줄은 까닭도 안 바뀐다), 설치 시각(`installed_at` 을 초로 내린 값)보다 앞선 `event_time`(정수 초)의 사건은 재설치 뒤에 늦게 온 옛 사건이라 무시한다(보안 기록 `slack.stale_event`, 이유 `before_install` — 새 연결을 무효로 만들지 않는다). 벡터 `slack/events.json`. 같은 테넌트가 다시 설치하면 위 「설치」 ⑤ 의 `reconnect`. 감사 행위자는 로그인한 사람이 없는 요청이라 `anonymous` 다.

## 어댑터

Slot `slack.api`(어댑터 `http`·`fake`): `authorize_url(state, redirect_uri, scopes)`·`oauth_access(code, redirect_uri) → OAuthGrant(team_id, bot_token, bot_user_id, installed_by, team_name)`·`post_message`·`update_message`·`post_ephemeral`·`auth_revoke(token)`·`respond(url, text)`(`response_url` 로 본인에게만 보이는 글 — `response_type=ephemeral`·`replace_original=false`, 토큰 없음, 주소는 `hooks.slack.com` 만이고 아니면 `Rejected` 에 요청 0회, 4xx 는 `Rejected`·5xx 는 `Transient`)·`users_info`·`bot_channels`. `ok:false` 매핑: 인증 무효는 위 / `channel_not_found`·`not_in_channel`·`is_archived` → `Rejected`(`slack_channel`) / `ratelimited`·5xx·시간 초과 → `Transient` / 그 밖 `Rejected`. Slack 쪽 뿌리는 http 계정 `OPTIONS.API_BASE`(기본 `https://slack.com`) 하나다 — Web API 호출(`/api/…`)과 승인 화면(`/oauth/v2/authorize`)이 모두 이 뿌리를 쓴다. `https://` 만, 호스트가 `localhost`·`127.0.0.1`·`::1` 일 때만 `http://`(그 출처는 `OUTBOUND.ALLOW` 에도 있어야 관문이 통과시킨다). 경로·질의·끝 `/` 는 받지 않는다 — 어기면 `kit_slack.E003`(어댑터도 `KitConfigError`). 봇 토큰은 이 뿌리의 `chat.postMessage`·`chat.update`·`chat.postEphemeral`·`auth.revoke`·`users.info`·`users.conversations` 요청에만 실리고 리다이렉트는 따라가지 않는다(`core.outbound` `configured`).

## 입구 표

| 입구 | 서명 | 테넌트 결정 | 재전송 막기 | 사람 잇기 | 토큰 무효 표시 |
|---|---|---|---|---|---|
| OAuth 콜백 | state 서명·1회 | state 줄만 | `used_at` 조건부 | 시작한 사람·`slack.manage` | 해당 없음 |
| interactivity | v0·5분 창 | 본문 `team.id` | Outbox 키 | 처리기 첫 단계 | 사람 잇기·거부 글의 `SlackClient` 호출(앱 `handle` 은 Slack 을 부르지 않는다) |
| Events | 같음 | 본문 `team_id`(해제 전 줄) | 조건부 전이·`event_time` ≥ 설치 시각 | 해당 없음 | 사건이 직접(`mark_invalid`) |
| Outbox `post`·`draw`·`reply` | 해당 없음 | 행의 테넌트 | 키·`seq` | 해당 없음 | `SlackClient` |
| 서비스·HTTP(채널 목록 `slack.read`, 연결·해제 `slack.manage`) | 해당 없음 | 문맥 | 해당 없음 | 호출자 스코프 | `SlackClient`(해제의 `auth.revoke` 는 커밋 뒤) |
| 관리 명령 `kit_slack`(시스템 주체 `cli`)·admin(읽기 전용+`disconnect`, Django 권한 ∧ `slack.manage`) | 해당 없음 | 인자·행 | 해당 없음 | 위 | `status` 는 읽기만 |

`SlackClient` 밖의 어댑터 호출은 AST 시험이 막는다.

관리 입구: admin(`SlackInstallation`·`SlackCard` 읽기 전용, 문맥 테넌트의 줄만, 봇 토큰 칸 없음, 액션 `disconnect` 하나는 `slack.manage`)과 `manage.py kit_slack status [--tenant <slug>]`(읽기만)·`kit_slack disconnect --tenant <slug>`(시스템 주체는 스코프를 보지 않고 테넌트는 인자). 둘 다 `service.disconnect` 를 부르므로 HTTP·admin·앱 호출·관리 명령이 모두 같은 「커밋 뒤 폐기」 약속을 지킨다(각 입구 시험 `test_slack_gaps.py`). `demo_seed` 가 한빛에 가짜 team 의 설치를 하나 둔다.

## 시험

위치 `django/tests/slack/`. fake 로 돈다. 벡터 `spec/vectors/slack/`: `signature.json`(Slack 공식 서명 예시)·`block-actions.json`(공식 `block_actions` 꼴).

- 서명(interactivity·Events): 맞음 / 틀림 / 시각 밖(299초 통과·301초 거부) / 헤더 없음.
- 같은 요청 두 번 → 처리기 한 번. 다른 team·해제·재연결 필요는 0회. `X-Tenant` 위조 무시.
- 사람 잇기(`test_slack_denials.py`, 벡터 `link-denied.json`): 맞는 한 명 / 게스트(제한·초제한·탈퇴·봇) / 둘 이상 / 없음(메일 비공개·멤버 아님·정지·비활성·다른 테넌트만) / `user.team_id` 다름 — 거부마다 처리기 0회·보이는 글 하나·`slack.link_denied`. 2시간 지난 카드(2시간 딱은 통과)·앱 처리기 거부 셋(`NotPermitted`·`Rejected`·`Conflict`)·글 못 올림 삼킴·`Transient` 는 재시도.
- 카드(`test_slack_cards.py`, 벡터 `card-delivery.json`): 게시 줄 하나·같은 키 중복 0 / 일시 오류 두 번 뒤 성공 / `Transient` 7번째까지 재시도·8번째 `dead` / `channel_not_found`·`not_in_channel` 곧바로 `dead` / 이미 오른 카드는 다시 안 올림 / 끊긴 설치는 Slack 호출 0 / 옛 `seq` 건너뜀 / `redraw` 는 그 테넌트·그 대상만 / 채널 목록: `slack.read`만·다른 테넌트 주체·연결 없음·HTTP 401·403·404·일시 오류 503.
- Outbox: `Transient` 8번째 `dead`, `Rejected` 곧바로 `dead`.
- 토큰 무효·다시 연결(`test_slack_invalid.py`, 벡터 `events.json`·`transitions.json`): `SlackClient` 메서드 다섯이 모두 `invalid_auth` 에 표시(한 번)·다른 오류는 표시 없음 / `post`·`draw` Outbox·사람 잇기·앱 처리기 안 호출·HTTP 채널 목록에서의 표시 / 표시 뒤 보내기 `dead`·새 `post_card`·`redraw`·채널 목록 404·서명된 단추 무시·채널 설정 그대로 / Events: `url_verification`(서명 틀림 401·머리 없음 400)·`app_uninstalled`·봇 `tokens_revoked`·사용자 토큰만이면 무시·재전송 한 번·모르는 team·해제된 team·`X-Tenant` 위조 무시·설치 전 옛 사건 무시 / 같은 테넌트 재설치는 같은 줄 `reconnect`(카드 이어짐·보내기 재개)·다른 team `already_connected`·다른 테넌트 `team_taken`·무효 줄도 `disconnect` 가능 / 마이그레이션 `0003` 되돌림.
- 설치(`test_slack_oauth.py`): state 1회·기한·다른 사람(남이 써도 줄이 타지 않음)·권한 잃음·위조·취소·`slack_error`·`team_taken`·`already_connected`·재설치·끊은 뒤 새 줄·`X-Tenant` 무시·비밀이 기록에 없음. 연결 끊기: 성공·권한 없음·로그인 없음·CSRF·다른 테넌트·두 번째. 카드: 옛 `seq`·2시간 지난 카드·`channel_not_found`·`not_in_channel`. 로그·감사·오류에 토큰·서명 없음.
- 입구 표(`test_slack_entrances.py`): `SlackClient` 밖 어댑터 호출·`slots` 직접 사용 AST 검사 / 서명 입구(interactivity·Events) 서명 틀림·헤더 없음·301초 → 거부·아무 일 없음, 맞는 서명은 위조 `X-Tenant` 를 무시하고 본문 team 의 테넌트 / admin: 문맥 테넌트의 줄만·토큰 칸 없음·읽기 전용·`slack.read`∧Django 권한·`disconnect` 는 `slack.manage`(없으면 403, 두 번째는 경고)·다른 테넌트 관리자 무효 / `kit_slack status` 읽기만·토큰 미출력, `disconnect` 인자 테넌트·없는 테넌트·설치 없음·두 번째 / `E001`·`E002`. 데모 한 바퀴(`example/tests/test_slack_scenario.py`): `demo_seed` → `kit_slack status` → `disconnect`.
- 빈 곳 셋(`test_slack_gaps.py`, #351·#352·#364): 끊기가 커밋된 뒤 `auth.revoke`(HTTP·admin 액션·`kit_slack disconnect`·서비스 직접 호출 각각)·바깥 롤백이면 폐기 0회·줄 `connected` 그대로·재설치로 바뀐 토큰이 아닌 잠근 줄의 토큰을 폐기·실패해도 끊김+`slack.token_revoked` 기록·`needs_reconnect` 는 건너뜀 / `team.name` 저장·재설치 갱신·빈 값은 안 지움 / 끊긴 team 단추의 `response_url` 본인 답(Outbox 한 줄·재전송 한 번·주소 없음·틀림은 줄 없음·`TEXTS` 로 글 바꿈)·`response_url` 검사 표 / `CardResult` 본인 답+그리기 / `UNCHANGED` 는 `chat.update` 0, `None` 반환은 그대로 다시 그림 / 본인 답 뒤 다시 그리기·감사 실패는 답·그리기 줄·처리기 효과 모두 없음, 본인 답 뒤 거부는 거부 글만 / `TEXTS` 다섯 열쇠·`E004`(공백뿐인 값 포함)·`E005` / 알림 만료(재시도 직전 판정·`done`+`card_expired`·설정 기본값과 건별 값·만료 없음은 그대로·그리기 건너뜀·`lookup` 이 `expired_at` 에서 `card_expired` 를 채움).
- http 어댑터(`test_slack_http_api.py`, 가짜 전송): 기본 뿌리 `https://slack.com` / 바꾼 뿌리가 승인 화면·`oauth.v2.access`·`chat.postMessage`·`users.info` 에 쓰임 / 로컬 http 는 `OUTBOUND.ALLOW` 가 있어야 / 리다이렉트 안 따라감·토큰은 교환 요청에 없음 / `ok:false`·429·5xx 갈래 / 틀린 `API_BASE` → `kit_slack.E003`·`KitConfigError` / `auth.revoke`(Bearer·오류 갈래)·`team.name` 읽기·`respond`(hooks 주소·토큰 없음·남의 주소는 요청 0·404·503).

fake 는 Slack 처럼 조건부로 답한다(`auth.revoke` 한 토큰은 이후 `invalid_auth`, `respond` 는 `fake.RESPONSES` 에 쌓는다). 실계정 시험 없음.

### 실계정 미확인

문서·예시로만 맞춘 것 — 실계정에서 아직 확인하지 않았다.

- `auth.revoke` 가 봇 토큰(`xoxb-`)에도 통하는지, 폐기 직후 같은 토큰의 응답(`invalid_auth` 가 곧바로 오는지).
- `response_url` 의 쓸 수 있는 횟수·기한(문서: 30분 안 5번)과 `replace_original=false` 로 보낸 ephemeral 이 `chat.postEphemeral` 과 같게 보이는지. 만료·이미 쓴 주소의 응답 코드(여기서는 4xx → `Rejected`).
- 앱이 제거된 team 의 단추가 실제로 어떻게 오는지(끊은 직후 눌린 단추만 대상이다).
- `oauth.v2.access` 응답의 `team.name` 이 항상 오는지(없으면 빈 글로 둔다).

## 범위 밖

Slack 앱 자체, 앱 화면·단추 뜻, slash command, 메시지 이벤트·대화 봇, Enterprise Grid, 사용자 토큰, 모달, 채널 설정, 카드 삭제.

## 다음 판 후보

- `already_connected` 판정이 토큰 교환 뒤라 거절돼도 Slack 쪽에 설치가 남는다 — `POST /install/` 에서 미리 거른다.
- 해제 뒤 같은 team 재연결 때 옛 카드(해제 줄에 묶임)의 단추·redraw.
