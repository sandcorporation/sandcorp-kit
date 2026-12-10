# slack — Slack 연결·카드 (M18, `kit_slack`)

테넌트가 Slack 워크스페이스를 연결하면 앱이 채널에 카드를 올리고 단추 눌림을 받아 처리한다. 모듈은 설치·서명 검사·테넌트 결정·사람 잇기·카드 게시와 다시 그리기·토큰 무효 표시만 한다. 카드 모양과 단추 뜻은 앱 몫. 새 이벤트는 없다.

Django 앱 `sandcorp_kit.slack`(extras `[slack]` httpx). 의존: core·audit·perm·privacy.

## 설정

```python
SANDCORP_KIT = {
    "SLOTS": {"slack.api": "http"},   # 시험·데모 "fake"
    "ADAPTERS": {"slack.api": {"http": {"default": {"ID": "<Slack 앱 id>",
        "OPTIONS": {"CLIENT_ID": "…", "CLIENT_SECRET": "…"}}}}},
    "SLACK": {
        "SIGNING_SECRET": "…",
        "REDIRECT_URI": "https://<호스트>/kit/slack/oauth/callback/",
        "RETURN_URL": "/settings/slack",  # core 「리다이렉트 대상」
        "SCOPES": ["chat:write", "users:read", "users:read.email", "channels:read"],
        "STALE_AFTER": "2h",
    },
}
```

`kit_slack.E001` 필수 설정 빠짐, `E002` http 계정에 `CLIENT_ID`·`CLIENT_SECRET` 없음. 비밀(봇 토큰·signing secret·client secret)은 설정·봉인 필드로만 두고 로그·오류·감사 줄·Outbox payload·admin 에 쓰지 않는다.

## 데이터 모델

| 모델 | 칸 |
|---|---|
| `SlackInstallation`(`tenant` FK, TenantScoped 아님) | `team_id`·`bot_token`(`EncryptedField`, 필드 공개 `secret`)·`bot_user_id`·`installed_by`(user id)·`installed_at`·`status`·`reconnect_reason`·`reconnect_needed_at`·`disconnected_at`·`live_team_id`·`live_tenant_id`(해제 전 team·테넌트, 해제하면 null — 각각 유일) |
| `SlackInstallState`(TenantScoped 아님) | `nonce`(유일)·`tenant`·`started_by`·`expires_at`(10분)·`used_at` |
| `SlackCard`(TenantScoped) | `installation`·`target_kind`·`target_id`·`channel`·`ts`(게시 전 null, (설치, 채널, ts) 유일)·`posted_at`·`last_state`·`draw_seq`·`drawn_seq` |

`status` 전이표(M0.2 ②): `connected`·`needs_reconnect`·`disconnected`. 간선 `mark_invalid`(connected → needs_reconnect, 이유·시각)·`reconnect`(→ connected)·`disconnect`({둘} → disconnected, 토큰을 지운다). 끝 상태에서 나가는 간선은 없다 — 해제한 team 의 새 연결은 새 줄(해제 줄은 옛 카드용으로 남고 안 되살린다), connected 의 재설치는 토큰만 바꾼다. **테넌트당 `disconnected` 아닌 설치는 하나**다 — 다른 team 은 먼저 `disconnect`.

## 설치(OAuth v2)

1. `POST /kit/slack/install/`(스코프 `slack.manage`, 세션 CSRF) — `SlackInstallState` 를 쓰고 `{"authorize_url"}` 을 준다. `state` = `<nonce>.<서명>`(nonce·테넌트·시작한 사람 결속).
2. `GET /kit/slack/oauth/callback/?code&state` — 테넌트는 state 줄에서만. 순서: ① `error=access_denied` → `cancelled` ② state 서명·존재·기한·`used_at` 조건부 UPDATE(1회)·세션 주체가 시작한 사람이고 아직 `slack.manage` — 하나라도 틀리면 `state_mismatch` ③ `oauth.v2.access` 교환(어댑터) → Slack `ok:false`·일시 오류는 `slack_error` ④ team 이 다른 테넌트에 `disconnected` 아닌 줄로 있으면 `team_taken`(보안 기록), 이 테넌트에 다른 team 의 그런 줄이 있으면 `already_connected` ⑤ 설치 줄을 쓴다(감사 `slack.installed`).
3. 끝은 `RETURN_URL?slack=connected|error&reason=<실패 이유>`.
4. `POST /kit/slack/disconnect/`·서비스 `disconnect`(스코프 `slack.manage`) — 감사 `slack.disconnected`.

## 받기

`POST /kit/slack/interactivity/`(CSRF 없음). 본문 `payload=<JSON>`. `type` 이 `block_actions` 가 아니면 200 무시.

1. 헤더 `X-Slack-Request-Timestamp`·`X-Slack-Signature` 없음·모양 틀림 → 400. `|지금−ts| > 300초` → 401 `signature_expired`. `v0=hex(HMAC-SHA256(SIGNING_SECRET, "v0:<ts>:<원본 본문>"))` 을 상수 시간으로 비교, 다르면 401 `invalid_signature`. 모두 보안 기록 `slack.signature`.
2. 테넌트는 **서명된 본문의 `team.id` 가 가리키는 연결된 설치 줄**로만 정한다(호스트·쿼리·`X-Tenant` 는 보지 않는다). 그런 줄이 없으면 200 + 보안 기록 `slack.unknown_team`, 일은 없다.
3. Outbox `slack.interaction` 을 쌓고 200 을 빈 본문으로 준다(호출 없이 3초 안). 멱등 키 `slack:<team_id>:<trigger_id>` — 같은 요청이 다시 와도 행 하나. payload 에는 `team_id`·`user`·`channel.id`·`message.ts`·`action_id`·`trigger_id` 만 옮긴다(`token`·`response_url` 은 버린다).

처리기(Outbox `slack.interaction`, 테넌트 문맥 안 — 먼저 행의 `team_id` 의 연결된 설치가 그 테넌트의 것인지 다시 찾고 아니면 `NotFound` 로 `dead`): ① **사람 잇기** ② `(설치, channel.id, ts)` 로 `SlackCard` 를 찾는다(없으면 거부, 단추 `value` 불신) ③ `posted_at` 이 `STALE_AFTER` 보다 오래되면 「웹에서 여세요」 ephemeral ④ `action_id`(`<접두사>:<동작>`)의 접두사로 처리기를 찾아 부른다 ⑤ 돌려준 상태로 감사 `slack.action`(행위자는 이어 준 멤버 — 처리기가 남기는 감사도 같다)을 쓰고 카드를 다시 그린다. 앱 처리기가 `NotPermitted`·`Rejected`·`Conflict` 를 올리면 그 글을 ephemeral 로, `Transient` 는 Outbox 재시도(8번째 `dead`).

## 사람 잇기

모두 맞을 때만 잇는다. 아니면 거부 + ephemeral + 보안 기록 `slack.link_denied`(`meta.reason`).

| 조건 | 거부 `reason` |
|---|---|
| 본문 `user.team_id` = 설치 `team_id` | `wrong_team` |
| `users.info`(봇 토큰)의 `is_restricted`·`is_ultra_restricted` 둘 다 거짓, `deleted`·`is_bot` 아님 | `guest` |
| 그 메일(대소문자 무시)이 그 테넌트 활성 `Membership` 의 사용자(`get_user_model()`, `get_email_field_name()` 칸·`is_active`) **딱 한 명**과 같다 | `no_member`(없음·메일 비공개)·`ambiguous`(둘 이상) |

보이는 글은 `guest` 만 따로, 나머지는 「연결된 계정이 없습니다」 하나다. 메일은 저장·기록하지 않는다. 이어지면 `Principal(kind="user", via="api")` 에 `membership_scopes(membership.id)` 로 스코프를 채우고 `user_id`·`tenant_id`·`membership_id` 를 넣어 처리기에 준다(스코프 검사는 앱 몫).

## 처리기 등록·카드

```python
slack.register_card_kind("order", prefix="order", handle=fn, render=fn)   # 앱 ready, Registry `slack.card_kinds`
# handle(ctx) -> str   ctx = (tenant, membership, principal, target_kind, target_id, action)
# render(tenant, target_id) -> CardView(state, text, blocks)   # 지금 상태를 읽는다
slack.post_card(principal, kind, target_id, channel)   # 호출자 트랜잭션에 SlackCard + Outbox
slack.redraw(kind, target_id)                          # 상태가 바뀌면 앱이 부른다
```

- `post_card`·`redraw`·`refresh_channels` 는 그 테넌트의 `connected` 설치 하나로 한다(없으면 `slack_not_connected`).
- 게시: `chat.postMessage` 뒤 `ts`·`posted_at` 저장. 키 `slack.post:<card id>`. Slack 에 멱등 키가 없어 게시 뒤 저장 전에 죽으면 한 번 더 오를 수 있다.
- 다시 그리기: `draw_seq` 를 올리고 Outbox `slack.card.draw`(키 `<card id>:<seq>`). 처리 때 `seq < drawn_seq` 면 건너뛰고, 아니면 **그때의** `render` 로 `chat.update` 하고 `drawn_seq`·`last_state` 를 쓴다 — 옛 재시도가 새 그림을 덮지 않는다.
- 채널 목록: `slack.refresh_channels(principal)`(스코프 `slack.read`) = `users.conversations`(공개, 봇이 든 채널)를 끝까지 읽는다. 저장 없음. `GET /kit/slack/channels/`. 스코프 둘은 perm 에 등록.

## 토큰 무효·앱 제거

`SlackClient` 한 곳이 Slack API 를 부른다. 어댑터가 `invalid_auth`·`token_revoked`·`account_inactive`·`not_authed` 를 `NotPermitted`(`code=slack_auth_invalid`)로 올리면 클라이언트가 `mark_invalid` 하고 그대로 올린다 — 그 줄은 `dead`. 채널 설정은 그대로. `POST /kit/slack/events/`(서명 검사 같음): `url_verification` 은 `challenge` 를 돌려주고, `app_uninstalled`·`tokens.bot` 이 비지 않은 `tokens_revoked` 는 `team_id` 의 설치를 `mark_invalid` 한다. 재전송은 조건부 전이라 한 번만 듣는다. 같은 테넌트의 재설치는 `reconnect`.

## 어댑터

Slot `slack.api`(어댑터 `http`·`fake`): `authorize_url`·`oauth_access`·`post_message`·`update_message`·`post_ephemeral`·`users_info`·`bot_channels`. `ok:false` 매핑: 인증 무효는 위 / `channel_not_found`·`not_in_channel`·`is_archived` → `Rejected`(`slack_channel`) / `ratelimited`·5xx·시간 초과 → `Transient` / 그 밖 `Rejected`. 연결은 `slack.com` 고정.

## 입구 표

| 입구 | 서명 | 테넌트 결정 | 재전송 막기 | 사람 잇기 | 토큰 무효 표시 |
|---|---|---|---|---|---|
| OAuth 콜백 | state 서명·1회 | state 줄만 | `used_at` 조건부 | 시작한 사람·`slack.manage` | 해당 없음 |
| interactivity | v0·5분 창 | 본문 `team.id` | Outbox 키 | 처리기 첫 단계 | 처리기의 Slack 호출 |
| Events | 같음 | 본문 `team_id` | 조건부 전이 | 해당 없음 | 사건이 직접 |
| Outbox `post`·`draw` | 해당 없음 | 행의 테넌트 | 키·`seq` | 해당 없음 | `SlackClient` |
| 서비스·HTTP(채널 목록 `slack.read`, 연결·해제 `slack.manage`) | 해당 없음 | 문맥 | 해당 없음 | 호출자 스코프 | `SlackClient` |
| 관리 명령 `kit_slack`(시스템 주체 `cli`)·admin(읽기 전용+`disconnect`, Django 권한 ∧ `slack.manage`) | 해당 없음 | 인자·행 | 해당 없음 | 위 | `status` 는 읽기만 |

`SlackClient` 밖의 어댑터 호출은 AST 시험이 막는다.

## 시험

위치 `django/tests/slack/`. fake 로 돈다. 벡터 `spec/vectors/slack/`: `signature.json`(Slack 공식 서명 예시)·`block-actions.json`(공식 `block_actions` 꼴).

- 서명(interactivity·Events): 맞음 / 틀림 / 시각 밖(299초 통과·301초 거부) / 헤더 없음.
- 같은 요청 두 번 → 처리기 한 번. 다른 team·해제·재연결 필요는 0회. `X-Tenant` 위조 무시.
- 사람 잇기: 맞는 한 명 / 게스트 / 둘 이상 / 없음 / `user.team_id` 다름.
- Outbox: `Transient` 8번째 `dead`, `Rejected` 곧바로 `dead`. `invalid_auth` 한 번이면 `needs_reconnect`·이후 보내기 `dead`, `app_uninstalled` 재전송 한 번.
- 설치: state 1회·기한·다른 사람·취소·`team_taken`·`already_connected`·재연결. 카드: 옛 `seq`·2시간 지난 카드·`channel_not_found`·`not_in_channel`. 로그·감사·오류에 토큰·서명 없음.

fake 는 Slack 처럼 조건부로 답한다. 실계정 시험 없음.

## 범위 밖

Slack 앱 자체, 앱 화면·단추 뜻, slash command, 메시지 이벤트·대화 봇, Enterprise Grid, 사용자 토큰, 모달, 채널 설정, 카드 삭제.

## 다음 판 후보

- `slack.interaction` 의 앱 처리기·감사·redraw 쌓기를 한 트랜잭션에 두고 `lookup` 이 그 흔적으로 끝남을 판정(재시도 때 이중 호출 막기).
- `already_connected` 판정이 토큰 교환 뒤라 거절돼도 Slack 쪽에 설치가 남는다 — `POST /install/` 에서 미리 거른다.
- 해제 뒤 같은 team 재연결 때 옛 카드(해제 줄에 묶임)의 단추·redraw.
