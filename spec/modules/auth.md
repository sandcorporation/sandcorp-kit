# auth — 로그인·소셜·토큰

의존: core, audit, perm. extras `[auth]`(pyjwt[crypto], authlib — 인가 서버).

## 설정

읽기 입구는 `sandcorp_kit.auth.conf.auth_settings()`(타입 있는 `AuthSettings`) 하나다 — 다른 모듈은 `AUTH` 딕셔너리를 날로 읽지 않는다.

```python
SANDCORP_KIT["AUTH"] = {
    "MODES": ["session"],                 # 기본. session · authorization_server · resource_server
    "LOCK_FAILURES": 5, "LOCK_WINDOW": 900,   # 실패 잠금(회/초)
    "RECENT_AUTH": 600,                   # 최근 인증(초)
    "RESET_TTL": 1800,                    # 재설정 링크(초)
    "LOGIN_ID_IN_AUDIT": "raw",           # 실패·잠금 감사의 아이디 칸: raw(기본) · hash · omit
    "RESET_URL": "https://<관리자 주소>/password/reset",
    "TOTP_ISSUER": "<서비스 이름>",
    "KEY_ENCRYPTION_KEY": "<환경변수에서>",  # TOTP 비밀·서명 개인키 암호화
    "PROVIDERS": {                        # 소셜 — google·kakao·naver, 또는 type "oidc"(「설정 OIDC 제공자」)
        "kakao": {"client_id": "...", "client_secret": "...", "redirect_uri": "(선택)"},
        "company": {"type": "oidc", "issuer": "https://idp.example.test",
                    "client_id": "...", "client_secret": "...",
                    "post_logout_redirect_uri": "https://<앱>/signed-out/"},  # (선택) 로그아웃 때 제공자 세션도 끝낸다
    },
    "ON_FIRST_SOCIAL_LOGIN": "app.auth.first_login",  # (선택) profile -> user | None
    "ALLOW_SOCIAL_LOGIN": "app.auth.allow_login",     # (선택) 로그인마다 profile -> bool. True 만 들인다
    "TRUSTED_ISSUERS": [                  # 자원 서버 — 받는 외부 issuer 허용 목록
        {"iss": "https://idp.example", "jwks_uri": "https://idp.example/jwks.json",
         "audience": "https://api.example/api", "tenant_claim": "tenant",
         "algorithms": ["EdDSA", "RS256"], "typ": "at+jwt", "check_nbf": True,   # 뒤 셋은 기본값. typ 은 목록도 된다 ["at+jwt", "JWT"]
         "scope_map": {"admin": ["booking.*"], "editor": "booking.update"},   # (선택) 평면 스코프 → 키트 스코프
         "scopes_supported": ["admin", "editor"]},  # (선택) 메타데이터·401 에 알리는 발급자 쪽 이름
    ],
    "ON_FIRST_FEDERATED_LOGIN": "app.auth.first_federated",  # (선택) access -> user | None
    "ALLOW_FEDERATED_USER": "app.auth.allow_federated",  # (선택) 사람 연합 토큰의 요청마다 access -> bool. True 만 들인다
    "ON_BEARER_REJECTED": "app.auth.bearer_rejected",  # (선택) (request, reason) -> None — 401 사유를 받는다
    "PROTECTED_PATHS": ["/api", "/mcp"],  # (선택) Bearer 를 검증할 경로 접두. 없거나 비면 전 경로
    # 인가 서버(MODES 에 authorization_server)
    "ISSUER": "https://<고객 도메인>",       # iss·메타데이터 주소의 바탕
    "RESOURCES": ["https://<고객 도메인>/api", "https://<고객 도메인>/mcp"],  # RFC 8707 자원 = aud
    "SCOPES": ["booking.read", ...],      # 인가 서버·보호 자원 메타데이터 scopes_supported(openid 는 인가 서버 쪽에만 늘 들어간다)
    "LOGIN_URL": "/kit/auth/login/",      # authorize 가 로그인 안 한 사람을 보내는 곳
    "CONSENT_TEMPLATE": "kit_auth/consent.html",  # (선택) 동의 화면
    "EXTRA_CLAIMS": "app.auth.extra_claims",      # (선택) (user, client) -> dict, ID 토큰에 더함
    "CIMD": True,                         # client_id 가 https 주소인 공개 클라이언트 허용
    "CIMD_SCOPES": ["booking.read"],      # CIMD 클라이언트가 청할 수 있는 스코프
    "CIMD_MAX_CLIENTS": 1000,             # CIMD 클라이언트 행 상한
    "CIMD_ALLOW": ["https://claude.ai/..."],  # (선택) 허용 client_id 목록 — 있으면 목록 밖은 가져오기 전에 거부
    "REFRESH_REUSE_GRACE": 0,             # 리프레시 회전 직후 재전송 유예(초, 0~300). 기본 0 = 유예 없음
}
```

`MODES` 는 켜는 것을 정한다. `session` 이 없으면 세션 HTTP(`auth.http.router`·`social_router`) 전부 404(메서드와 상관없이), `authorization_server` 가
없으면 인가 서버 끝점 404·키트 자신의 토큰 불신, `resource_server` 가 없으면 `TRUSTED_ISSUERS` 를 무시한다.
모르는 값·목록 아닌 값은 시스템 점검 오류 `kit_auth.E001`, `resource_server` 없이 `TRUSTED_ISSUERS` 만 있으면
경고 `kit_auth.W006`. `scope_map` 의 값이 스코프 패턴이 아니면 시스템 점검 오류 `kit_auth.E004`(기동 시).
`PROTECTED_PATHS` 가 접두 목록이 아니면(문자열 하나, `/` 로 시작하지 않는 값) `kit_auth.E003`, `RESOURCES`·MCP `RESOURCE`·`TRUSTED_ISSUERS[i].audience`(절대 URI 일 때, `resource_server` 모드에서) 의 경로가 접두 밖이면 경고 `kit_auth.W007`(그 자원은 Bearer 를 받지 못한다).
`ON_BEARER_REJECTED` 가 불러올 수 있는 함수 경로가 아니면 `kit_auth.E005`. `REFRESH_REUSE_GRACE` 가 0~300 의 정수가 아니면 `kit_auth.E006`. `TRUSTED_ISSUERS[i].typ` 이 문자열도 비어 있지 않은 문자열 목록도 아니면 `kit_auth.E007`, `TRUSTED_ISSUERS[i].check_nbf` 가 불리언이 아니면 `kit_auth.E008`.
`TRUSTED_ISSUERS[i].scopes_supported` 가 스코프 이름(RFC 6750 `scope-token`) 목록이 아니면 `kit_auth.E011`, `ALLOW_FEDERATED_USER` 가 불러올 수 있는 함수 경로가 아니면 `kit_auth.E012`.
`SCOPES` 가 목록(문자열 하나는 아니다)이 아니거나 원소가 RFC 6750 `scope-token` 이 아니면 `kit_auth.E013`.
`CIMD_SCOPES` 가 목록(문자열 하나는 아니다)이 아니거나 원소가 스코프 패턴(`<자원>.<동작>`·`<자원>.*`·`*`)도 `openid` 도 아니면 `kit_auth.E014`. `authorization_server` 모드에서 `CIMD` 를 켰는데 `SCOPES` 가 비면 경고 `kit_auth.W008`(「CIMD」 `scope` 없는 요청).
`ALLOW_SOCIAL_LOGIN` 이 불러올 수 있는 함수 경로가 아니면 `kit_auth.E009`. `PROVIDERS[이름]` 에 `type` 이 있는데 `"oidc"` 가 아니거나 프리셋 이름이거나, `issuer` 가 https 주소가 아니거나, `id_token_alg` 가 `RS256`·`EdDSA` 가 아니거나(`null`·빈 문자열은 비움), `scope` 에 `openid` 가 없거나, 적은 `post_logout_redirect_uri` 가 절대 https 주소가 아니면 `kit_auth.E010`. `post_logout_redirect_uri` 를 적은 제공자가 있는데 `SESSION_ENGINE` 이 세션을 쿠키에 담는 `signed_cookies` 면 `kit_auth.E015`(「로그아웃과 제공자 세션」).
`LOGIN_ID_IN_AUDIT` 이 `raw`·`hash`·`omit` 이 아니면 기동 때 오류 `kit_auth.E002`
(조회 시점이 아니다 — 검사를 건너뛰고 잘못된 값이 와도 원문은 남기지 않는다, 곧 `omit` 처럼 닫힌다).
`AUTH` 절이 dict 가 아닌 것도 같은 `kit_auth.E002` 이고, 검사를 건너뛴 런타임에서도 아이디 칸은 `omit` 이다.

## 비밀 저장

| 값 | 저장 |
|---|---|
| 비밀번호·클라이언트 비밀 | Django 비밀번호 해시 |
| 재설정 링크·인가 코드·리프레시 토큰·확인 코드 | `HMAC-SHA256(key = SHA-256("sandcorp-kit:auth:" + SECRET_KEY), "<용도>:" + 값)` 16진 — 원문은 저장하지 않는다 |
| TOTP 공유 비밀·서명 개인키 | `KEY_ENCRYPTION_KEY` 의 SHA-256 을 키로 한 Fernet(AES-128-CBC + HMAC) 암호문. 내보내는 API 없음 |

모델의 이런 필드는 `kit_fields` `secret` 이라 감사·로그·목록에 나가지 않는다(core 「필드 공개」).

## 세션 로그인

| 단계 | 규칙 |
|---|---|
| 비밀번호 | Django `authenticate`. 틀린 비밀번호·없는 아이디·비활성 사용자는 모두 401 `invalid_credentials`(구분 없음). |
| 실패 잠금 | 아이디(앞뒤 공백 제거·소문자)의 해시마다 실패를 센다. 창(`LOCK_WINDOW`) 안 실패가 `LOCK_FAILURES` 이상이면 맞는 비밀번호도 429 `login_locked`. 없는 아이디도 같이 잠긴다(존재가 드러나지 않는다). 성공하면 그 아이디의 실패를 지운다. |
| 감사의 아이디 | 실패·잠금(`auth.login.failed`) 감사 `meta` 의 아이디 칸은 `LOGIN_ID_IN_AUDIT` 을 따른다. `raw`(기본) = `meta.username` 에 입력 원문 앞 150자. `hash` = `meta.username_hash` 에 `HMAC-SHA256(key, "audit-login:" + 아이디(공백 제거·소문자))` 16진 — 잠금 키(`login:` 접두)와 다른 용도 접두라 감사 값으로 잠금 표를 거슬러 찾을 수 없고, 같은 아이디는 같은 값이라 반복 시도는 묶인다. `omit` = `meta` 에 아이디 칸이 없다. 입구(HTTP `login/`·`login/totp/`·`reauth/`, `login_password`)와 까닭(비밀번호 틀림·없는 아이디·비활성·잠금·TOTP 틀림) 모두 같다. 성공 감사에는 원래 아이디가 없다(`meta.method` 만). |
| TOTP | 확인된 TOTP 가 있는 사용자는 비밀번호 단계가 `{"status": "totp_required"}` 를 내고 세션에 대기 표시만 남긴다(로그인 아님, `TOTP_PENDING_TTL` 300초). 코드 단계가 틀리면 실패로 센다. |
| 성공 | `django.contrib.auth.login` — 세션 ID 재발급(세션 고정 방지), 최근 인증 시각 기록. |
| 로그아웃 | POST 만(GET 405), CSRF 검사, 세션 삭제. 응답은 204, 로그인 제공자의 세션도 끝낼 주소가 있으면 200(「로그아웃과 제공자 세션」). 둘 다 `Cache-Control: no-store`. |

### TOTP

RFC 6238: HMAC-SHA-1, 30초 칸, 6자리. 공유 비밀은 20바이트 base32(채움 `=` 없음). 지금 칸과 앞뒤 한 칸까지 받고,
받은 칸 번호를 `last_step` 에 두어 **같은 칸 이하의 코드는 다시 받지 않는다**(재생 방지). 켜기는 최근 인증 뒤
`POST totp/`(비밀·`otpauth://` URI, 확인 전) → `POST totp/confirm/` 코드로 확인. 끄기(`DELETE totp/`)는 최근 인증. 설정도 최근 인증이며, 확인된 TOTP 위에 다시 설정하면 확인 전까지 꺼지므로 `auth.totp.disabled`(`meta.reason = "reset"`)를 남긴다.
벡터 `spec/vectors/auth/totp.json`.

## 최근 인증

로그인·재인증(`POST reauth/` 비밀번호 + TOTP 가 켜졌으면 코드) 시각을 세션에 둔다. 계정 연결·해제·비밀번호 변경·TOTP
끄기·TOTP 켜기는 그 시각이 `RECENT_AUTH`(600초) 안이어야 하고, 아니면 401 `reauth_required`.
`sandcorp_kit.auth.session.require_recent_auth(request)` 로 다른 모듈(승인 큐 등)도 같은 규칙을 쓴다.

## 비밀번호 변경·재설정

- 변경(`POST password/`): 최근 인증 필요. 지금 세션은 남고(`update_session_auth_hash`) 그 사용자의 다른 세션은 끊긴다.
- 재설정 요청(`POST password/reset/` `{"email"}`): 계정이 있든 없든 언제나 202 `{"status": "sent"}`. 있으면 활성 사용자마다
  링크 토큰(32바이트 무작위, 해시만 저장, `RESET_TTL` 30분)을 만들어 `RESET_URL?token=<토큰>` 메일.
- 재설정(`POST password/reset/confirm/` `{"token","password"}`): 맞는 해시·안 쓴·만료 전 토큰만, 1회. 틀리면 400 `invalid_token`.
  Django 비밀번호 검사기를 거친다(틀리면 400 `invalid_args`, `fields.password`). 성공하면 그 사용자의 다른 재설정 토큰도 모두 쓴 것으로.
- 비밀번호가 바뀌면 Django 세션 인증 해시가 달라져 **그 사용자의 다른 세션이 다음 요청에서 모두 끊긴다**. 신호
  `sandcorp_kit.auth.signals.password_changed(user)` — `kit_auth` 가 받아 그 사용자의 살아 있는 리프레시 패밀리를 모두 폐기한다
  (`revoke_reason="password_changed"`, 감사 `auth.refresh.revoked` 1건: `meta.reason`·`meta.families`).
  키트 밖의 변경 길(Django `SetPasswordForm`·admin 비밀번호 폼·`changepassword`·`set_password()`/`set_unusable_password()` 뒤
  `save()`)도 같다: 사용자 모델 저장 때 비밀번호 해시가 저장된 것과 다르면 같은 폐기·감사를 남긴다.
  `QuerySet.update(password=…)` 는 모델 신호가 없어 잡지 못한다 — 그 길을 쓰면 `password_changed` 를 직접 보낸다.

## 소셜 로그인

authkit `login` 이식. 제공자마다 기능을 선언한다(`ProviderCaps(oidc, pkce, nonce)`).

| 제공자 | 기능 | 신원(`provider_sub`) | 검증 |
|---|---|---|---|
| `google` | OIDC·PKCE S256·nonce | ID 토큰 `sub` | ID 토큰 RS256(JWKS `kid`), `iss` ∈ {`https://accounts.google.com`, `accounts.google.com`}, `aud` = `client_id`(목록이면 `azp` 도), `azp` 있으면 `client_id`, `exp`(30초 여유), `nonce` 상수 시간 비교 |
| `kakao` | OAuth 2.0·PKCE S256 | `GET /v2/user/me` 의 `id`(정수) | 프로필 200·`id` 정수. 이메일 확인 = `is_email_valid` ∧ `is_email_verified` |
| `naver` | OAuth 2.0(state 만) | `GET /v1/nid/me` 의 `response.id` | `resultcode` = `"00"`·`response.id`. 이메일 확인 정보가 없어 `email_verified` 는 거짓. 토큰 요청에 `state` 를 함께 보낸다 |

- 시작: 새 `state`(·PKCE 검증자·`nonce`)를 세션에 한 칸 둔다(새 시도가 옛 시도를 지운다). 연결(`intent=link`)은 로그인·최근 인증이 먼저.
- 콜백 순서: 시도를 꺼낸다(뒤가 실패해도 사라진다) → 제공자·`state` → 600초 → `error` → `code` → 토큰 교환(`client_secret_post`, 200·JSON·`access_token`·`token_type` Bearer, 64KB·5초) → ID 토큰 또는 프로필 API.
- 거부는 400 `social_login_failed`, `reason` 은 단계 이름(`config`·`discovery`·`state`·`expired`·`denied`·`exchange`·`token`·`profile`). 보안 기록 `auth.login.failed`, `meta.reason` = `social_<단계>`.
- 로그인: `(provider, provider_sub)` 로 연결된 사용자 → 세션 로그인과 같은 길(TOTP 가 켜졌으면 그 단계, `auth.login.succeeded` `meta.method` = `social:<제공자>`). 연결이 없으면 `ON_FIRST_SOCIAL_LOGIN(profile)` — 없거나 `None` 이면 401 `identity_not_linked`(보안 기록 `not_linked`, 같은 이메일 사용자가 있으면 `same_email`). 자동 병합 없음. 비활성 사용자는 `inactive`.
- `next`: `core.redirect.safe_next` 를 통과한 같은 사이트 상대 경로(`/…`)만 받고 콜백 뒤 302(콜백에서 한 번 더 거른다). 절대 주소·`//`·`\`·제어 문자는 버려 JSON.

### 설정 OIDC 제공자

`PROVIDERS[<이름>]` 에 `"type": "oidc"` 를 두면 코드 수정 없이 OIDC 발급자 하나를 소셜 제공자로 더한다(프리셋 이름 `google`·`kakao`·`naver` 는 쓰지 못한다). `type` 이 없으면 지금 동작 그대로다 — 프리셋만 받고 나머지 이름은 404 `unknown_provider`.

| 키 | 뜻 |
|---|---|
| `type` | `"oidc"`(필수) |
| `issuer` | 발급자 식별자(필수, https). `iss` 와 글자 그대로 비교한다 — 끝 슬래시·대소문자 정규화 없음 |
| `client_id`·`client_secret`·`redirect_uri` | 프리셋과 같다(`redirect_uri` 기본은 이 키트의 콜백 주소) |
| `authorize_url`·`token_url`·`jwks_uri` | (선택) 직접 주는 끝점. 셋을 다 주면 발견 문서를 받지 않는다. 일부만 주면 나머지를 발견 문서에서 읽는다(준 값이 이긴다) |
| `scope` | 기본 `openid`. `openid` 가 들어 있어야 한다 |
| `post_logout_redirect_uri` | (선택) 로그아웃한 뒤 제공자가 사용자를 돌려보낼 앱 주소 — 적은 제공자만 「로그아웃과 제공자 세션」이 켜진다. 절대 https 주소(개발은 `OUTBOUND.ALLOW` 가 연 출처만 http). 다듬지 않고 글자 그대로(끝 슬래시 포함) 보내며 요청 값으로 바꿀 수 없다. 인증 서버에 같은 주소를 글자 그대로 등록해야 한다 |
| `id_token_alg` | (선택) `RS256` 또는 `EdDSA`. 이 밖의 값(`none`·HS 계열, 문자열 아닌 값 포함)은 설정 오류. 비우면(없음·`null`·빈 문자열) 아래 「ID 토큰 알고리즘」 |

- 발견: `GET <issuer 끝 슬래시 뗀 것>/.well-known/openid-configuration`(관문 `configured` 전송기, issuer 와 같은 출처, 한도 `METADATA`). 문서의 `issuer` 는 설정의 `issuer` 와 글자 그대로 같아야 하고 `authorization_endpoint`·`token_endpoint`·`jwks_uri` 가 있어야 하며 모두 https 여야 한다(`OUTBOUND.ALLOW` 가 그 출처를 열어 둔 개발 환경만 http 가능). 받기는 전역 잠금 밖에서 하고 캐시 저장만 잠근다. 성공은 600초 캐시, 받기·모양·issuer 실패는 로그인을 닫는다(400 `social_login_failed`, 사유 `discovery`). 실패 뒤 60초는 다시 받지 않는다.
- ID 토큰 알고리즘(제공자마다 하나 — 헤더 `alg`·JWKS 키·검증 허용 목록이 모두 이 값):
  - `id_token_alg` 를 주면 그 값만 쓴다. 발견 문서를 받았고 그 `id_token_signing_alg_values_supported` 목록에 이 값이 없으면 경고 로그를 남긴다(값은 바꾸지 않는다).
  - 비우고 발견 문서를 받으면, 그 목록에 있는 값을 `RS256`·`EdDSA` 순서로 고른다(광고 순서는 보지 않는다 — `RS256` 을 광고하면 `RS256`).
  - 목록에 둘 다 없으면(빈 목록·목록 아닌 값 포함) 시작·콜백을 거부한다: 400 `social_login_failed` 사유 `discovery`, 보안 기록 `meta.detail` = `no_common_id_token_alg`, 경고 로그.
  - 발견 문서에 필드가 없으면(OIDC Discovery 는 REQUIRED) `RS256` 으로 두고 경고 로그를 남긴다.
  - 끝점 셋을 다 줘서 발견 문서를 받지 않으면 `RS256` 이다 — `EdDSA` 발급자는 `id_token_alg` 를 적는다.
  - 위 경고 로그(설정값이 목록에 없음·필드 없음·겹치는 값 없음)는 발견 문서를 받을 때마다 한 번이다 — 캐시의 같은 문서를 시작·콜백이 다시 읽어도 남기지 않는다. 거부의 보안 기록은 요청마다 남는다.
  - ID 토큰 헤더 `alg` 가 고른 알고리즘과 다르면 거부(`token`)하고 보안 기록 `meta.detail` = `alg_mismatch`, 경고 로그에 헤더 `alg`(앞 20자)·고른 알고리즘을 남긴다. 헤더 `alg` 가 `RS256`·`EdDSA` 면 「`id_token_alg` 를 적는다」 안내를, 아니면 「지원하지 않는 alg」를 붙인다.
- 시작: `GET social/<이름>/start/?next=` — 위 「소셜 로그인」 시작과 같다. state·PKCE S256·`nonce` 를 모두 쓰고 `scope`·`code_challenge_method=S256` 을 싣는다. `next` 는 `safe_next` 를 통과한 상대 경로만(열린 리다이렉트 금지).
- 콜백: 위 「소셜 로그인」 콜백 순서 그대로. ID 토큰은 구글과 같은 한 길(`social._verify_id_token`)로 검증한다 — 헤더 `alg` 가 위에서 정한 알고리즘과 같고, `kid` 의 JWKS 키(RS256·EdDSA 키만, 같은 알고리즘)로 서명 → `iss` = 설정 `issuer`(글자 그대로) → `aud` 에 `client_id`(여럿이면 `azp` 도) → `exp`(30초 여유) → `nonce`(상수 시간). 서명 틀림·`alg: none`·HS 혼동·발견 문서와 토큰의 `iss` 불일치는 모두 거부(`token`). 신원은 `(이름, sub)`, `SocialProfile.issuer` 에 검증한 `iss` 가 실린다.
- 허용 훅 `ALLOW_SOCIAL_LOGIN(profile) -> bool`: 모든 소셜 **로그인**(`intent=login`)과 **연결**(`intent=link`) 둘 다에 불린다. 로그인은 연결 조회·`ON_FIRST_SOCIAL_LOGIN` 보다 먼저 부르고(`ON_FIRST_SOCIAL_LOGIN` 은 연결이 없을 때 한 번 가입 정책을 묻는다), 연결은 최근 인증을 본 뒤 연결 행을 찾기 전에 부른다. `profile.provider`·`profile.issuer`·`profile.sub` 로 판정한다. `True` 만 들인다 — `False`·그 밖의 값·예외는 거부해 세션(연결이면 `ExternalIdentity` 행)을 만들지 않고 401 `identity_not_linked`, 보안 기록 로그인 `auth.login.failed`·연결 `auth.identity.link_refused`, 둘 다 `meta.reason` = `not_allowed`(`meta` 에 `provider`·`issuer`, 그리고 `sub` 는 `LOGIN_ID_IN_AUDIT` 을 따라 `raw`=`sub`·`hash`=`sub_hash`·`omit`=없음 — 코드·토큰 원문은 남기지 않는다). 예외는 경고 로그 한 줄에 예외 클래스 이름만 남긴다(메시지·값 없음). 훅이 없으면 부르지 않는다(지금 동작).
- 신원 식별: 연결 행은 `(이름, sub)` 로 찾고 `ExternalIdentity.issuer`(연결할 때 검증한 `iss`)를 함께 못 박는다. 찾은 행의 `issuer` 가 지금 설정 발급자와 다르면 — 같은 이름 아래 발급자를 바꿨거나 `issuer` 가 빈 옛 행 — 로그인(401 `identity_not_linked`)·연결(409 `identity_in_use`)을 거부하고 보안 기록 `meta.reason` = `issuer_changed`(`provider`·`issuer`·`linked_issuer`·`sub`(`LOGIN_ID_IN_AUDIT`))를 남긴다. 자동으로 다시 묶지 않고 행은 그대로다(옮기려면 앱이 행을 직접 고친다). 프리셋 제공자는 `issuer` 가 늘 빈 값이라 지금 동작 그대로.
- 이메일이 같다고 기존 계정에 묶지 않는다(위 「소셜 로그인」 — 사유 `same_email`).
- 소셜 길만 붙이기: 로그인이 설정 OIDC 제공자뿐인 앱은 `api.add_router("kit/auth/", social_router())`(`sandcorp_kit.auth.http.social_router`)만 붙인다 — 비밀번호 로그인·재설정·TOTP 길(`router()`)은 열리지 않는다. 기본(`link=True`)은 `social/<이름>/start/`·`callback/` 과 `social/identities/`(목록·끊기)다. 세션 로그인까지 쓰는 앱은 `router()` 와 `social_router()` 를 같은 접두에 둘 다 붙인다. URL 이름 `kit-auth-*` 는 그대로고, `redirect_uri` 를 설정하지 않으면 콜백 주소는 시작 요청이 지난 마운트의 `kit-auth-social-callback`(`kit_reverse`)이다. `social_router(link=False)` 면 `start/`·`callback/` 두 길만 열고 로그인만 받는다 — `intent=link` 시작(콜백에서 `link` 로 끝나는 시도도)은 400 `invalid_args`(`fields.intent`: `["invalid"]`, 신원 없음), 보안 기록 `auth.identity.link_refused` `meta.reason` = `link_disabled`. `MODES` 에 `session` 이 없으면 이 길들도 404 다.
- 시험: `testing.FakeOidcIssuer(issuer, client_id, client_secret, net=, id_token_alg=)` — 발견 문서·authorize·토큰 끝점·JWKS 를 낸다. `id_token_alg`(`RS256` 기본·`EdDSA`)의 시험 전용 고정 키(RSA·Ed25519)로 ID 토큰을 서명하고, JWKS 는 그 공개키를, 발견 문서의 `id_token_signing_alg_values_supported` 는 그 값을 낸다. `end_session_endpoint`(기본 `None` — 발견 문서에 없음)를 정하면 발견 문서에 싣는다. `config(discover=)` 가 제공자 설정 dict, `tamper`(`discovery`·`id_token`·`id_token_alg`(`HS256`·`none`·`EdDSA` — `EdDSA` 는 JWKS 에 없는 일회용 키)·`bad_signature`·`id_token_exp_offset`·`network_down`)로 다음 응답 하나를 바꾼다.

### 로그아웃과 제공자 세션

`POST logout/` 은 앱 세션만 지우므로 제공자(인증 서버) 세션은 남는다 — 여러 사람이 쓰는 PC 에서 다음 사람이 로그인을 누르면 묻지 않고 앞사람 계정으로 들어갈 수 있다. 제공자 설정에 `post_logout_redirect_uri` 를 적으면(OIDC RP-Initiated Logout 1.0) 로그아웃이 제공자 로그아웃 주소를 돌려주고, 앱이 사용자를 거기로 보낸다. 안 적은 제공자는 전과 완전히 같다 — 세션에 토큰을 두지도 않는다.

- 세션에 두는 것: 로그인이 끝난 세션에 `kit_auth_method`(`password`·`social:<제공자>`)와, 켠 제공자로 로그인했으면 `kit_auth_id_token`(검증 `_verify_id_token` 을 통과한 ID 토큰). 토큰은 로그인이 끝난 세션에만 둔다 — TOTP 대기 중에는 대기 표시 안에만 있다가 코드 단계가 끝나면 옮긴다. 대기가 지났거나(`TOTP_PENDING_TTL`) 새 로그인이 끝나면 대기 표시와 함께 사라진다. 실패한 로그인·거부된 로그인(허용 훅·연결 없음·비활성)·검증을 못 넘은 토큰은 남기지 않는다. 같은 사람이 다시 로그인해도(세션 데이터가 이어진다) 방법·토큰은 늘 새 로그인의 것으로 덮거나 지운다. 계정 연결(`intent=link`)로 받은 토큰은 두지 않고, 연결은 지금 로그인한 방법의 토큰을 건드리지 않는다.
- `session.logout(request) -> str | None`: 앱 세션을 지우는 것이 늘 먼저다. 그 뒤 발견 문서(`discover(issuer)`, 600초 캐시·실패 60초, 관문 한도 `METADATA` — 연결 3초·전체 5초)의 `end_session_endpoint` 에 `id_token_hint`(토큰이 있을 때만)·`client_id`·`post_logout_redirect_uri` 를 덧붙인 주소를 돌려주고, 못 만들면 `None`. 끝점 주소에 이미 있는 질의는 그대로 앞에 둔다. 발견 실패·예외가 나도 로그아웃은 끝난다(`None`). `end_session_endpoint` 가 문자열이 아니거나 https 가 아니면(개발은 `OUTBOUND.ALLOW` 출처만 http) 없는 것으로 보고, 이 때문에 로그인이 막히지는 않는다.
- 제공자 고르기: 세션의 방법 표시가 `social:<제공자>` 면 그 제공자. 표시가 없으면(이 기능 전에 로그인한 세션) 그 사람에게 이어진 제공자 가운데 켠 것이 딱 하나일 때만 그 제공자(`id_token_hint` 없이 — 제공자가 사용자에게 확인을 받는다). 이 기능 뒤의 비밀번호 로그인은 표시로 가려 늘 보내지 않는다.
- HTTP `POST logout/`: 주소가 없으면 204, 있으면 200 과 `{"end_session_url": "…"}`. 두 응답 모두 `Cache-Control: no-store`(주소에 ID 토큰이 든다).

| 갈래 | 앱 세션 | 돌려주는 것 | 사용자가 보는 것 |
|---|---|---|---|
| 끝점 있음 — 토큰 있음 | 지움 | 200 `end_session_url`(`id_token_hint`·`client_id`·`post_logout_redirect_uri`) | 앱이 그 주소로 보낸다 → 제공자 로그아웃 → 설정한 돌아올 주소 |
| 끝점 있음 — 토큰 없는 옛 세션(방법 표시 없음, 켠 제공자가 하나) 또는 표시 `social:<제공자>` 인데 토큰 없음 | 지움 | 200 `end_session_url`(`id_token_hint` 없음) | 제공자가 로그아웃을 확인받는다 → 돌아올 주소 |
| 끝점 없음(문서에 없음·문자열 아님·https 아님) | 지움 | 204 | 앱 로그아웃만 |
| 발견 실패(받기·모양·issuer 실패) 또는 예외 | 지움 | 204 | 앱 로그아웃만 |
| 설정 안 함(`post_logout_redirect_uri` 없음) | 지움 | 204(세션에 토큰도 없고 발견 문서도 받지 않는다) | 전과 같다 |
| 비밀번호 로그인(이어진 제공자가 있어도) | 지움 | 204 | 앱 로그아웃만 |

- 비밀: ID 토큰·돌려주는 주소는 로그·감사·오류 보고·화면에 적지 않는다(`Callback.id_token` 은 `repr` 에도 없다). 실패 로그는 예외 클래스 이름만 남긴다. 주소는 응답으로만 나간다 — 프록시가 그 질의를 접근 로그에 남기지 않게 한다.
- 점검: `post_logout_redirect_uri` 가 절대 https 주소(개발은 `OUTBOUND.ALLOW` 출처만 http)가 아니면 `kit_auth.E010`. 켠 제공자가 있는데 `SESSION_ENGINE` 이 세션을 통째로 쿠키에 담는 `signed_cookies` 면 `kit_auth.E015` — ID 토큰이 브라우저로 나간다.
- 앱이 할 일: `session.logout` 의 반환값 또는 응답의 `end_session_url` 로 사용자를 보낸다(화면 클라이언트 `@sandcorp-kit/ui` 의 `logout()` 은 주소 또는 `null` 을 돌려준다). 인증 서버에 `post_logout_redirect_uri` 와 같은 주소를 글자 그대로 등록한다. `form-action` CSP 를 쓰는 앱은 인증 서버 출처를 더한다.

### 외부 신원

`ExternalIdentity(user, provider, provider_sub, issuer, email, email_verified, display_name, linked_at)`, `(provider, provider_sub)` 유일. `provider_sub` 는 글자 그대로 비교한다(「외부 식별자 비교」).

- 연결: 최근 인증. 다른 사용자에 이미 연결된 신원이면 409 `identity_in_use`(보안 기록 `auth.identity.link_refused`). 같은 사용자면 그대로.
- 해제: 최근 인증. 비밀번호가 없는(`has_usable_password()` 거짓) 사용자의 마지막 신원은 409 `last_identity`. 남의 신원은 404.

### 바깥 호출

바깥 HTTP 는 모두 관문 전송기(core.md 「안전한 외부 HTTP」)를 거친다 — 사설 주소·http·설정 밖 출처는 거부(설정 출처 전송기 `configured` — issuer 와 같은 출처의 JWKS 등 — 에서만 `SANDCORP_KIT["OUTBOUND"]["ALLOW"]` 의 출처 예외. CIMD·issuer 와 다른 출처의 JWKS 같은 `public` 은 예외 없음), 환경 변수 프록시를 따르지 않고 응답 압축을 받지 않는다.

- 소셜: 제공자마다 `configured` 전송기 하나(`social.transmitter_for(client)`, 한도 `API`). 출처는 `token_url`·`userinfo_url`. `client_secret` 은 토큰 요청(POST 그 경로)의 폼 칸에만, 액세스 토큰은 사용자 정보 요청(GET 그 경로)에만 bearer 로. 리다이렉트를 따르지 않는다. 거부·실패·비200·JSON 아님·객체 아님 → `social_login_failed`(사유 `exchange`·`profile`).
- JWKS: `jwks.JwksCache(url, issuer=)`(상태 — 받은 키·시각 — 는 상태 백엔드의 `KitCache` 에 둔다: redis 면 프로세스가 나누고 db·memory 면 프로세스 안. authkit J1–J5: TTL 600초, 모르는 `kid` 재조회 60초에 한 번, 실패 중 옛 키 유지, RS256·EdDSA 키만). `jwks_uri` 가 issuer 와 같은 출처면 그 출처 `configured`, 다르면 `public`(구글 `www.googleapis.com` 처럼) — 둘 다 한도 `METADATA`, 자격증명 없음.
- `sandcorp_kit.auth.outbound` — `network()`·`use_network(net)`: auth 의 바깥 호출이 쓸 관문 `Network`(시험 이음매), `jwks_transmitter(url, issuer)`, `read_json(reply)`.

### 시험 도구

`sandcorp_kit.auth.testing.FakeProviders(recorded_dir, clients, net=)` — 관문 `FakeNetwork`(`net`, 없으면 새것) 위의 가짜 구글·카카오·네이버. `use_network(fakes.network)` 로 꽂으면 키트의 호출이 관문 검사를 그대로 거친 뒤 닿는다. 제공자 이름은 공인 주소 `FAKE_PUBLIC_IP` 로 풀린다(`net` 의 `dns` 가 먼저 정한 이름은 그대로 — 사설 해석 시험). `spec/vectors/auth/recorded/<제공자>/` 의 공식 문서 예시 응답을 재생하고, 코드 1회·클라이언트·`client_secret`·`redirect_uri`·PKCE 를 검사한다. 구글 ID 토큰은 시험 고정 RSA 키로 서명. 모르는 이름은 해석 실패(실네트워크 없음). `fakes.calls` 는 받은 요청들. 실제 개발자 앱 로그인은 L03.

## 자원 서버

외부 issuer(또는 K10 키트 자신)가 발급한 액세스 토큰(RFC 9068 `at+jwt`)으로 API 를 부른다. authkit `tokens`·`resource`·`django` 이식.

### 토큰 검증

`sandcorp_kit.auth.tokens.validate_access_token(token, audience=None)` → `AccessToken` 또는 `TokenRejected(reason)`. 순서와 `reason`:

| 단계 | 거부 `reason` |
|---|---|
| JWT 모양 | `malformed` |
| 서명 안 된 `iss` 가 `TRUSTED_ISSUERS` 에 있음(문자열 정확히 같음). 허용 목록 밖 issuer 의 JWKS 는 받지 않는다 | `untrusted_issuer` |
| 헤더 `typ` 이 그 issuer 의 허용 값 중 하나(기본 `at+jwt`, `application/` 접두 허용, 대소문자 무시). 헤더에 `typ` 이 없으면 거부. 기본 설정에서 ID 토큰(`JWT`)은 거부 | `typ` |
| 헤더 `alg` 가 issuer 의 `algorithms` 안, `kid` 있음(`HS256`·`none` 거부) | `alg` |
| JWKS 에 `kid` 가 있고 키 종류가 `alg` 와 맞음(모르는 `kid` 는 60초에 한 번 재조회) | `unknown_kid` |
| 서명 | `signature` |
| 필수 클레임 `iss sub aud exp iat jti client_id`, 타입(`scope` 는 공백 구분 문자열, 테넌트 클레임은 문자열) | `claims` |
| `aud` 가 issuer 의 `audience`(또는 인자 `audience`)와 문자열로 정확히 같음(목록 `aud` 거부) | `audience` |
| `exp` + 30초 여유 | `expired` |
| `nbf` 가 있으면 정수이고(아니면 `claims`) 지금 + 30초 여유 ≥ `nbf`. issuer 의 `check_nbf: false` 면 이 단계와 `nbf` 타입 검사를 건너뛴다 | `not_yet_valid` |
| 등록 검사 `register_check(fn)`(K10 회수 키 등) | 검사가 정한다 |

#### 발급자별 `nbf` 검사 `check_nbf`

`TRUSTED_ISSUERS[i]["check_nbf"]`(불리언, 기본 `true`). `true`(또는 없음)면 위 표대로 `nbf` 가 있으면 검사한다 — 지금 동작 그대로. `false` 면 그 issuer 의 토큰은 `nbf` 를 **전혀 보지 않는다**: 값이 미래여도, 숫자가 아니어도(`claims` 거부도 하지 않는다) 통과하고, `nbf` 가 없는 토큰은 어느 쪽이든 통과한다. 이 발급자에만 적용하고(다른 발급자·키트가 발급한 토큰은 그대로), 불리언이 아니면 `kit_auth.E008`.

#### 발급자별 `typ` 허용 값

`TRUSTED_ISSUERS[i]["typ"]` 는 그 issuer 의 액세스 토큰 헤더 `typ` 으로 받을 값이다. 문자열 하나(예전 모양 그대로) 또는 비어 있지 않은 문자열 목록. 비교는 대소문자를 무시하고 `application/` 접두를 뗀 꼴로 한다(설정 값도 같은 꼴로 읽는다). 없으면 `at+jwt`(RFC 9068). `typ=JWT` 로 액세스 토큰을 내는 발급자는 `["at+jwt", "JWT"]` 처럼 적어 준다.

- 이 발급자에만 적용한다. 다른 발급자와 키트가 발급한 토큰(늘 `at+jwt`)은 건드리지 않는다.
- 허용 목록 밖의 값, 그리고 `typ` 헤더가 없는 토큰은 허용 목록이 무엇이든 거부(`typ`)한다. 빈 문자열(`""`)은 `typ` 을 아예 보지 않는다(RFC 9068 을 따르지 않는 IdP 의 마지막 수단).
- `JWT` 를 허용하면 그 발급자의 ID 토큰이 액세스 토큰 자리에 오는 것을 `typ` 으로는 못 막는다. 같은 `aud`·`client_id`·스코프 검사에 맡겨진다 — 발급자가 액세스 토큰과 ID 토큰의 `aud` 를 가르는지 확인하고 허용한다.

사람 없는 클라이언트 토큰(`client_credentials`)의 판정(`AccessToken.is_client`): `client_id` 클레임이 비지 않고, `sub` 가 `client:` + `client_id`(인증 서버의 기계 토큰 — `acct` = `machine`) 이거나 `client_id` 와 같을 때(RFC 9068 §2.2 를 따르는 발급자)만이다. `client:` 로 시작해도 뒤 값이 `client_id` 와 다르면 사람 `sub` 이고, `acct` 클레임이 있는데 `machine` 이 아니면(`member` 등) 클라이언트가 아니다. 클라이언트는 `FederatedClient(iss, client_id)` 로 풀리며 `client_id` 열에는 **접두어 없는** `client_id` 클레임 값을 적는다(`kit_clients federated add <iss> <client_id> …` 의 `<client_id>` 도 그것이다 — `client:` 를 붙이지 않는다).

#### 발급자별 스코프 매핑 `scope_map`

MCP 도구·`require_scope`·`check()` 는 `<자원>.<동작>` 스코프만 받는다. `admin`·`editor`·`login` 같은 평면 스코프를 쓰는 외부 발급자는 `TRUSTED_ISSUERS[i]["scope_map"]` 으로 키트 스코프에 잇는다.

- 모양: 발급자 스코프 문자열 → 키트 스코프 패턴 목록(문자열 하나도 허용, 목록 하나로 받는다). **키**는 발급자가 정한 문자열이라 문법을 검사하지 않는다(공백 없는 비어 있지 않은 문자열). **값**은 `core.scopes.is_pattern` 으로 검사하고 틀리면 시스템 점검 오류 `kit_auth.E004`.
- **매핑 없는 스코프는 그대로** 둔다(`login`).
- 토큰 검증 직후 한 번 적용한다 — 서명·`aud`·`exp` 등을 모두 통과한 뒤 `AccessToken` 을 만들 때. `AccessToken.scopes` = 매핑이 끝난 실효 스코프, `AccessToken.raw_scopes` = 발급자가 준 원본, `claims["scope"]` = 원본 그대로. 거부된 토큰은 매핑하지 않는다.
- **그 발급자의 토큰에만** 적용한다(`iss` 로 고른 issuer 의 설정). 다른 발급자의 같은 이름 스코프, 키트가 발급한 토큰은 건드리지 않는다.
- 맵이 없으면 `scopes == raw_scopes` 이고 동작은 이전과 같다. 실효 스코프는 이어서 「주체」의 `delegated_scopes`(토큰 ∩ 역할) 를 거치므로 매핑이 역할 밖 권한을 주지는 못한다.

### 주체

`BearerMiddleware` 를 `AuthenticationMiddleware` 뒤, `TenantMiddleware` 앞에 둔다. `Authorization: Bearer` 가 없으면 아무것도 하지 않는다.

- **보호 경로.** `AUTH["PROTECTED_PATHS"]`(접두 목록)가 없거나 비어 있으면 지금처럼 전 경로에서 Bearer 를 검증한다. 있으면 **접두의 경로 경계에 맞는 경로**(`/api` 는 `/api`·`/api/x` 에 맞고 `/apiary` 에는 안 맞는다, 끝 `/` 는 무시, `/` 는 전부)에서만 검증·연결하고, **그 밖 경로의 Bearer 는 읽지 않고 통과**시킨다 — 거절·보안 기록·토큰 속성(`kit_access_token`)·연합 주체 생성이 모두 없다. `/oauth/`·`/.well-known/` 제외는 접두와 무관하게 먼저다.
  - `CredentialBoundary`(「세션 경계」)도 같은 규칙이다: 보호 밖 경로의 Bearer 는 없는 것과 같아서 세션과 함께 와도 400 이 아니고 CSRF 도 면제하지 않는다.
  - 보호 경로 밖의 MCP 엔드포인트는 토큰이 없는 요청과 똑같이 401(`WWW-Authenticate` 포함)을 낸다. `protected_resource_metadata` 는 설정과 무관하게 공개다.
- 거부는 401 `invalid_token` + `WWW-Authenticate: Bearer error="invalid_token", scope="<그 자원의 scopes_supported>", resource_metadata="<보호 자원 메타데이터 주소>"`(`scope=` 는 「보호 자원 메타데이터」의 목록이 비어 있지 않을 때만), 보안 기록 `auth.token.rejected`(`meta.reason`). 토큰 값은 기록·응답에 남기지 않는다.
- **거절 사유 훅 `AUTH["ON_BEARER_REJECTED"]`**(선택, `모듈.함수`) — 401 을 내기 직전에 `hook(request, reason)` 을 **한 번** 부른다. 앱이 미들웨어를 감싸지 않고 거절 사유를 로그·계측에 남기는 자리다.
  - `reason` 은 닫힌 목록이다: 위 「토큰 검증」 표의 사유(`malformed`·`untrusted_issuer`·`typ`·`alg`·`unknown_kid`·`claims`·`signature`·`issuer`·`audience`·`expired`·`not_yet_valid`), 주체 해석의 `unmapped_subject`·`inactive_user`·`unknown_client`, 키트 인가 서버가 발급한 토큰의 회수 `revoked`(「인가 서버」 `register_check`), 공개 `register_check` 가 이 목록 밖의 사유로 거부한 토큰의 `other`(보안 기록 `meta.reason` 에는 원래 사유가 남고 훅에는 `other` 한 값으로 바꿔 넘긴다 — 목록은 닫혀 있다), MCP 입구가 검증된 토큰을 못 받은 때의 `missing`(Bearer 없음)·`outside_protected_paths`(Bearer 가 왔지만 `PROTECTED_PATHS` 밖이라 읽히지 않았다)·`unverified`(보호 경로 안인데 `BearerMiddleware` 가 없다). `missing`·`outside_protected_paths`·`unverified`·`other` 를 뺀 나머지는 보안 기록 `auth.token.rejected` 의 `meta.reason` 과 같은 문자열이다. **토큰 원문·클레임 값은 넘기지 않는다**(요청 객체는 앱 것이다).
  - **응답은 그대로다** — 본문·헤더에 사유를 더하지 않는다. 훅이 없으면(기본) 동작은 이전과 같다. 훅이 던지거나 경로가 풀리지 않아도 응답은 바뀌지 않는다(`sandcorp_kit.auth` 로거에 경고 한 줄, 예외 **클래스 이름만** — 문장에는 자격 증명이 섞일 수 있다). 훅은 동기 함수이고 DB·네트워크에 오래 매달리지 않는다(async 엔드포인트에서는 동기 구간에서 돈다).
  - **입구**: HTTP `BearerMiddleware`(검증 실패·`unmapped_subject`·`inactive_user`·`unknown_client`) · MCP 동기·async 엔드포인트(`missing`·`outside_protected_paths`·`unverified`·`aud` ≠ `MCP["RESOURCE"]` 의 `audience`) — 두 MCP 입구가 같은 본체라 같은 사유를 낸다. `PROTECTED_PATHS` 밖 HTTP 경로의 Bearer 는 거절이 아니라 무시라 훅이 없다(MCP 만 401 이라 `outside_protected_paths`). `MCP["PRINCIPAL_RESOLVER"]` 가 켜져 있으면 인증은 앱 몫이라 Bearer 훅은 불리지 않는다.
- **요청별 허용 판정 `AUTH["ALLOW_FEDERATED_USER"]`**(선택, `모듈.함수`) — 외부 발급자의 **사람** 토큰이 검증을 통과한 요청마다 `hook(access) -> bool` 을 부른다. `ON_FIRST_FEDERATED_LOGIN` 은 `(iss, sub)` 의 첫 연결에만 불리므로, 허용 목록에서 뺀 사람을 막는 자리는 이것이다.
  - `True` 만 들인다. `False`·`None`·그 밖의 값, 훅의 예외, 경로가 풀리지 않는 것은 모두 403 `forbidden`(core 오류 형식, `WWW-Authenticate` 없음)과 보안 기록 `auth.federated.refused`(`meta.reason` = `not_allowed`, 발급자와 `LOGIN_ID_IN_AUDIT` 을 따른 `sub`)다. 예외는 `sandcorp_kit.auth` 로거에 **클래스 이름만** 남긴다.
  - 가입 정책보다 **먼저** 부른다 — 거부된 첫 요청은 `ON_FIRST_FEDERATED_LOGIN` 을 부르지 않고 `FederatedSubject` 도 만들지 않는다.
  - 묻지 않는 토큰: 클라이언트 토큰(`AccessToken.is_client`), 키트 자신이 발급한 토큰, 검증에 실패한 토큰(지금처럼 401). 401 이 아니라 `ON_BEARER_REJECTED` 도 불리지 않는다.
  - 훅이 없으면 동작은 이전과 같다. 요청마다 도는 동기 함수라 DB·네트워크에 오래 매달리지 않는다(바깥 조회는 앱이 캐시한다).
  - 입구: `federated_user()` 한 곳이라 `BearerMiddleware` 를 거치는 모든 경로(REST `/api`, MCP 동기·async)가 같다.
- 사람 토큰: `FederatedSubject(iss, sub)` → 사용자. 다른 issuer 의 같은 `sub` 는 다른 사람. 매핑이 없으면 `ON_FIRST_FEDERATED_LOGIN(access)`(없거나 `None` 이면 `unmapped_subject`), 비활성 사용자는 `inactive_user`.
  - **첫 연결 경합.** 같은 `(iss, sub)` 의 첫 요청 둘이 동시에 오면(워커 둘 이상) 훅은 **잠금 밖에서 둘 다 돌 수 있다** — 그래서 `ON_FIRST_FEDERATED_LOGIN` 은 **멱등**이어야 한다(같은 `access` 에 같은 사용자를 돌려준다. 호출마다 새 사용자를 만들면 경합에서 진 쪽의 사용자는 쓰이지 못하고 남는다). 행 만들기는 `transaction.atomic()` 안에서 하고, 유일 제약 위반(`IntegrityError`)이면 `(iss, sub)` 를 **다시 읽는다**(잠금 읽기 — **MySQL** `REPEATABLE READ` 의 옛 스냅숏에 가리지 않게. **PostgreSQL** 은 바깥 트랜잭션이 `REPEATABLE READ` 이면 다시 읽기가 옛 스냅숏이라 행이 안 보이고 `IntegrityError` 가 그대로 올라간다 — 기본 `READ COMMITTED` 에서는 안전하니 요청 바깥에서 격리 수준을 올리지 않는다). 이긴 행의 사용자가 이 요청의 훅 사용자와 **같으면 그 사용자를 쓰고** 둘 다 성공한다(`FederatedSubject` 는 1행), **다르면** `unmapped_subject` 로 거절한다(401, 이긴 쪽 사용자로 처리하지 않는다). 다시 읽어도 행이 없으면(다른 까닭의 위반) 오류를 그대로 올린다. 비활성 사용자·훅이 `None` 은 위 규칙 그대로.
  주체는 `iss`·`sub` 그대로, `kind=user`, `via=api`, 실효 스코프 = 토큰 스코프 ∩ 문맥 테넌트 역할(`delegated_scopes`). 멤버십이 없거나 활성이 아니면 403 `tenant_forbidden`.
- 클라이언트 토큰: `FederatedClient(iss, client_id, active)` → `kind=client`, 실효 스코프 = 토큰 스코프 ∩ 그 테넌트의 `ClientRoleAssignment` 역할 스코프(배정 없으면 빈 집합). 등록 안 됐거나 꺼진 클라이언트는 `unknown_client`. 등록·역할·끄기는 「서비스 클라이언트 관리」.
- 테넌트 클레임(issuer 의 `tenant_claim`)은 해석기 `from_token_claim` 의 후보다. 헤더·서브도메인과 다르면 core 「테넌트 해석」대로 400.

### 데이터 모델

| 모델 | 필드 |
|---|---|
| `FederatedSubject` | `iss`, `sub`, `user`, `created_at`. `(iss, sub)` 유일 |
| `FederatedClient` | `iss`, `client_id`, `name`, `active`. `(iss, client_id)` 유일 |
| `ClientRoleAssignment` | `client`, `tenant`, `role`(`kit_perm.Role`), `granted_at`. `(client, tenant, role)` 유일 |

#### 외부 식별자 비교

외부에서 온 식별자 열 — `FederatedSubject.iss`·`sub`, `FederatedClient.iss`·`client_id`, `ExternalIdentity.provider_sub`, `OAuthClient.client_id` — 은 대소문자·악센트·끝 공백까지 **글자 그대로** 비교하고 유일 제약도 그렇게 건다(`sandcorp_kit.core.dbfields.ExactCharField`). MySQL 기본 collation(`utf8mb4_0900_ai_ci`)은 `alice` 와 `ALICE` 를 같다고 봐서 외부 발급자의 `sub=ALICE` 가 `sub=alice` 의 다른 사용자로 풀렸다.

- MySQL: 열에 NO PAD 이진 collation `utf8mb4_0900_bin`(8.0.17+). MariaDB: `utf8mb4_nopad_bin`(10.2+ — 지원 하한 10.5 에 있다). PostgreSQL·SQLite: 열 정의 그대로(원래 이진 비교).
- `utf8mb4_bin` 은 PAD SPACE 라 끝 공백을 무시하므로(`bob` = `bob␠`) 쓰지 않는다. **MySQL 8.0.17 미만은 지원하지 않는다** — NO PAD 이진 collation 이 없다. 시스템 검사 `kit_core.E161`(`check --database`·`migrate`)이 막고, 검사를 건너뛰어도 `kit_auth.0006` 과 열 정의가 `NotSupportedError` 로 멈춘다.
- 기존 행은 그대로 유효하다 — 이진 비교는 옛 collation 보다 더 잘게 가르기만 하므로 옛 유일 제약 아래 있던 행이 새 제약에서 충돌할 수 없다. 되돌리기(0005)는 대소문자만 다른 행이 생긴 뒤에는 유일 제약 때문에 실패한다.
- 소문자화 같은 정규화는 하지 않는다 — 발급자가 준 값이 곧 키다.

### 서비스 클라이언트 관리

`FederatedClient`·`ClientRoleAssignment` 행을 만들고 고치는 **유일한 입구**는 `sandcorp_kit.auth.clients` 의 서비스 함수다. 관리 명령 `kit_clients federated …` 와 앱 코드가 같은 함수를 부른다 — 규칙은 명령 쪽에 따로 없다. 다른 곳의 쓰기는 정적 검사 `tools/check_clients.py`(`K001`)가 실패로 본다(허용: `auth/clients.py`·마이그레이션·시험, 줄 끝 `# check_clients: allow — <까닭>`).

| 함수 | 하는 일 |
|---|---|
| `register_client(iss, client_id, role, *, principal, tenant=None, name="")` | `(iss, client_id)` 가 없으면 켜진 채로 만들고, `tenant`(생략하면 문맥 테넌트)에 역할을 배정한다. 같은 호출은 멱등. 이미 있는 클라이언트를 다른 `name` 으로 다시 등록하면 `InvalidArgs`(이름 바꾸기는 없다 — `name` 을 비우면 묻지 않는다) |
| `remove_role(iss, client_id, role, *, principal, tenant=None)` | 역할 배정을 푼다. 없는 배정은 그대로. 클라이언트 행은 남는다 |
| `disable_client(iss, client_id, *, principal)` / `enable_client(…)` | 끄기·켜기. 끄면 다음 요청부터 그 토큰은 `unknown_client`(401). 역할 배정은 그대로 남아 켜면 되살아난다. 이미 그 상태면 그대로 |
| `list_clients(iss=None)` | `(iss, client_id)` 순 `ClientInfo(iss, client_id, name, active, roles=(ClientRole(tenant, role), …), changed)` |

쓰기 함수는 모두 `ClientInfo` 를 돌려주고, `changed` 는 이 호출이 무언가를 바꿨나(멱등 호출이면 거짓)다. 목록은 늘 거짓이다.

- **주체**: 쓰기 함수(`register_client`·`remove_role`·`disable_client`·`enable_client`)는 `principal`(`core.principal.Principal`)을 **키워드 필수** 인자로 받는다 — 빠뜨리면 `TypeError`. 명령은 `ops.system_principal("cli:kit_clients", "cli")` 를 넘긴다.
- **테넌트 역할 배정·해제**(`register_client`·`remove_role`)는 `perm.roles.authorize_client_role` — `assign_role`·`unassign_role` 과 같은 규칙 — 을 지난다: 주체에 `member.manage` 가 있고 주체의 테넌트가 대상 테넌트와 같을 것(아니면 403 `insufficient_scope`), `owner` 역할은 owner 만(403 `role_protected`, `owner_only`), 배정은 역할의 스코프가 주체 스코프의 부분집합일 것(`delegation_ceiling`; 해제에는 상한이 없다). `system`·`job` 주체는 owner 로 본다. 거부는 보안 기록과 함께, 그 호출의 어떤 행도 만들지 않는다.
- **전역 끄기·켜기**(`disable_client`·`enable_client`)는 `FederatedClient` 가 테넌트에 속하지 않으므로 운영자(`kind=system`)만 한다. 테넌트 관리자·owner 라도 사용자 주체는 403 `forbidden`(보안 기록 `operator_only`).

- **검사**(`register_client`): `iss` 는 `TRUSTED_ISSUERS` 에 있는 것만 — 아니면 `InvalidArgs`(400). `client_id` 는 비어 있지 않고 앞뒤 공백이 없어야 한다. `role` 은 그 테넌트에 보이는 역할(전역 + 그 테넌트의 `kit_perm.Role.key`)만 받는다 — 없으면 `InvalidArgs`. 거부한 호출은 클라이언트 행도 남기지 않는다. 등록되지 않은 `(iss, client_id)` 를 해제·끄기·켜기 하면 `NotFound`. 해제·끄기·켜기는 이미 있는 행만 다루므로 설정에서 빠진 발급자의 옛 행도 끌 수 있다.
- **감사**: 바뀐 것마다 변경 기록 `auth.client.registered`(`active: [null, true]`)·`auth.client.role_assigned`·`auth.client.role_removed`(`roles: [전, 후]`, 그 테넌트의 역할 키 목록)·`auth.client.disabled`·`auth.client.enabled`(`active: [전, 후]`). `target_type` 은 `kit_auth.FederatedClient`, `meta` 에 `iss`·`client_id`(역할 기록은 `role`·`tenant` slug 도). 행위자는 넘긴 `principal`(명령은 `system`·`cli:kit_clients`·via `cli`). 전역 행인 클라이언트 자체의 기록(`registered`·`disabled`·`enabled`)은 문맥 테넌트와 상관없이 테넌트가 없고, 역할 기록은 그 배정의 테넌트다. 바뀐 것이 없는 호출(멱등)은 기록도 없다. 토큰·비밀은 다루지 않아 기록에도 없다.
- **동시 등록**: 같은 새 클라이언트의 동시 등록은 둘 다 성공한다. 진 쪽의 `get_or_create` 가 `IntegrityError` 를 올리면(MySQL REPEATABLE READ 는 일반 읽기로 그 행을 못 본다) 잠그는 읽기(`SELECT … FOR UPDATE`)로 다시 읽어 멱등을 지킨다. `registered`·`role_assigned` 기록은 만든 쪽만 남긴다.
- 마이그레이션 없음 — 켜짐 상태는 기존 `FederatedClient.active`(기본 켜짐).

### 보호 자원 메타데이터

RFC 9728. `api.add_router("", resource_router())`(`auth.http`, extra `ninja`) 가 `/.well-known/oauth-protected-resource[/<경로>]` 를 연다. 자원은 `TRUSTED_ISSUERS[*].audience` 와 인가 서버의 `RESOURCES`, 경로는 그 주소의 경로 부분이다.
응답: `resource`, `authorization_servers`(그 자원을 audience 로 둔 issuer 들 — 키트 자신의 `ISSUER` 가 먼저), `bearer_methods_supported: ["header"]`, `scopes_supported`(아래). 없는 자원은 404. 경로 끝의 `/` 는 있든 없든 같은 응답이다.

`scopes_supported` — 클라이언트가 이 자원에 청할 스코프 이름. 목록이 비면 필드를 내지 않는다.

- 키트 자신이 발급하는 자원(`RESOURCES`): `AUTH["SCOPES"]`.
- 신뢰 발급자의 자원: `TRUSTED_ISSUERS[i]["scopes_supported"]` — **발급자 쪽 바깥 이름**을 적는다(`scope_map` 을 거친 키트 이름이 아니다). 없으면 그 발급자의 몫은 없다. 이름은 RFC 6750 `scope-token`(공백·`"`·`\`·비 ASCII 없음, `kit_auth.E011`)이라 이스케이프하지 않는다. `AUTH["SCOPES"]`(`kit_auth.E013`)와 코드(`register_issuer`)로 넣은 issuer 의 값에서 그 꼴이 아닌 것은 빠진다. 목록이 아닌 값(문자열 하나)은 아무것도 알리지 않는다 — 인가 서버 메타데이터 `scopes_supported` 도 같다(`openid` 만 남는다).
- 한 경로를 여러 발급자가 같이 쓰면 **합집합**(중복 없이 정렬)이다. 발급자마다 이름이 다르면 클라이언트가 목록 전체를 한 인가 서버에 청해 `invalid_scope` 를 받을 수 있으니 자원을 나누거나 이름을 맞춘다.
- 목록은 클라이언트와 무관하다. 키트 인가 서버의 CIMD 클라이언트가 통째로 청하면 허용된 것만 발급한다(아래 「CIMD」 스코프 축소). 등록한 클라이언트는 허용되지 않은 스코프가 하나라도 섞인 요청을 거부한다.

**챌린지.** 401 의 `WWW-Authenticate` 는 같은 목록을 `scope="a b"` 로 싣는다(목록이 비면 `scope=` 없음). 403 `insufficient_scope` 에 싣는 스코프 이름은 **토큰 발급자가 아는 이름**뿐이다. 자리 셋이 같은 이름을 쓴다: MCP 의 `scope=`·JSON-RPC `data.scope`(mcp.md 「스코프」), REST 오류 본문의 `message`(`<이름> 스코프가 없다`, 이름을 못 정하면 `스코프가 없다`). 토큰은 요청에 붙은 검증된 것(`BearerMiddleware`)이고, 없으면 키트 스코프 그대로다. MCP 도구 안에서 `require` 가 거부한 결과(200, `isError`)의 문장도 같은 규칙이다. MCP 도구 호출에서 토큰에는 스코프가 있고 역할이 막은 것은 챌린지가 아니라 이름 없는 고정 문장의 도구 오류다(mcp.md 「스코프」). 앱이 직접 지은 문장은 바꾸지 않는다. 보안 기록의 동작 이름은 키트 스코프다.

- `scope_map`·`scopes_supported` 가 없는 발급자와 키트 자신: 이름이 같으니 요구 스코프 그대로.
- 둘 중 하나라도 있는 발급자: 알린 이름(`scopes_supported`, 없으면 `scope_map` 의 키) 가운데 매핑 뒤 값이 요구 스코프를 덮는 **가장 좁은 것 하나**. 덮는 이름이 없거나, 서로 더 좁지 않은 것이 둘 이상이거나, 고른 이름이 `scope-token` 이 아니면 싣지 않는다(키트 이름으로 되돌아가지 않는다).

`BearerMiddleware` 는 요청 경로가 속한 `RESOURCES` 항목(경로 접두가 가장 긴 것)을 audience 로 검증한다 — `/api` 용 토큰은 `/mcp` 에서 `audience` 로 거부. `/oauth/`·`/.well-known/` 은 건너뛴다.

### 시험 도구(자원 서버)

`sandcorp_kit.auth.testing.FakeIssuer(iss, jwks_uri, audience=, tenant_claim=, net=)` — Ed25519 키로 `token(sub, scope=, client_id=, tenant=, typ=, lifetime=, **덮어쓰기)` 을 서명하고 `FakeNetwork` 위에서 `jwks_uri` 를 내주는 가짜 IdP(`use_network(idp.network)`). `rotate()` 는 키를 바꾸고, `serving = False` 면 JWKS 연결이 실패한다.

## 인가 서버

`MODES` 에 `authorization_server`. OAuth 2.1 인가 코드 + PKCE(S256 만) + RFC 8707 `resource`(authorize 는 필수, token 은 선택) + OIDC. authlib 위에 짓는다. `api.add_router("", oauth_router())`(`auth.http`, extra `ninja`)로 사이트 뿌리에 둔다. CSRF 를 보지 않는 길은 `/oauth/token`·`/oauth/revoke`·`/oauth/userinfo` 뿐이다.
모든 엔드포인트는 https 로만 받는다(http 는 400 `insecure_transport`). OAuth 오류 응답은 RFC 6749 모양(`{"error", "error_description"}`), 설명은 ASCII.

| 엔드포인트 | 하는 일 |
|---|---|
| `GET·POST oauth/authorize` | 로그인 안 했으면 `LOGIN_URL?next=`. 테넌트는 문맥 테넌트, 없으면 활성 멤버십이 하나뿐일 때 그것, 아니면 400 `tenant_required`. 제3자 클라이언트는 동의 화면(`POST decision=allow|deny`, CSRF — CIMD 클라이언트는 이름 옆에 `client_id` 주소도 보인다), 퍼스트파티(`first_party`)와 이미 동의한 스코프는 바로 코드 |
| `POST oauth/token` | `authorization_code`·`refresh_token`. 응답 `Cache-Control: no-store` |
| `POST oauth/revoke` | RFC 7009. 리프레시 토큰을 내면 그 패밀리 폐기. 모르는 토큰도 200 |
| `GET·POST oauth/userinfo` | 키트가 발급한 `openid` 토큰만. `{"sub"}` |
| `GET oauth/jwks.json` | 공개키(`revoked` 제외) |
| `GET oauth/consents`·`POST oauth/consents/<id>/revoke` | 로그인한 사람의 동의 목록·철회(204) |
| `GET .well-known/oauth-authorization-server`·`openid-configuration` | RFC 8414 메타데이터. `code_challenge_methods_supported: ["S256"]`, `client_id_metadata_document_supported` |

### 요청 검사

| 단계 | 거부 |
|---|---|
| authorize: 클라이언트·`redirect_uri`(등록값과 정확히 같음) | 400 `invalid_client`·`invalid_request`(리다이렉트하지 않음) |
| authorize: `code_challenge_method=S256` 와 `code_challenge` | 리다이렉트 `invalid_request` |
| authorize: `resource` 가 정확히 하나이고 `RESOURCES` 안 | 리다이렉트 `invalid_target` |
| authorize: 스코프가 클라이언트 `allowed_scopes`(+`openid`) 안. CIMD 클라이언트는 겹치는 것이 하나라도 있으면 된다(「CIMD」 스코프 축소). `scope` 가 없거나 비면 거부 | 리다이렉트 `invalid_scope` |
| authorize: 동의 거부 | 리다이렉트 `access_denied` |
| token: 코드 1회(5분), 클라이언트·`redirect_uri` 같음, `code_verifier` | 400 `invalid_grant`. 쓴 코드를 다시 내면 그 grant 를 회수한다 |
| token: `resource` 는 선택(RFC 8707). 없으면 authorize 때 묶인 자원을 쓴다. 주면 정확히 하나이고 authorize 때와 같아야 한다(코드·리프레시 모두) — 등록 안 된 값도 다른 값이다 | 400 `invalid_target` |
| token: 코드 발급 뒤 grant 가 회수됨(`gv` 가 다름) | 400 `invalid_grant` |
| 클라이언트 인증: 공개는 `none` 만, 기밀은 `client_secret_basic`·`client_secret_post` | 401 `invalid_client` |

### 발급

- 액세스 토큰: `EdDSA` `at+jwt`, 10분. 클레임 `iss sub(사용자 pk) aud(resource 하나) scope client_id tenant(slug) jti iat exp gv`. 키트 안의 자원 서버는 `TrustedIssuer(key_source=keys.public_key)` 로 이것을 받는다(JWKS HTTP 없이 표에서 키를 읽는다).
- ID 토큰(`openid` 를 청했을 때만): `RS256`(클라이언트 `id_token_signed_response_alg`), 헤더 `kid`·`typ: JWT`, 클레임 `iss sub aud(client_id) iat exp nonce at_hash auth_time` + `EXTRA_CLAIMS` 결과(예약 클레임은 덮지 못한다). ID 토큰은 `typ` 이 달라 API 에서 거부된다.
- 리프레시 토큰: 불투명 30일, 쓸 때마다 회전. 이미 쓴 토큰을 다시 내면 패밀리 전체 폐기 + 보안 기록 `auth.token.reuse_detected`. 스코프는 처음 grant 의 것이고, 지금 허용 목록에서 빠진 것만 줄어든다.
  - **갱신 때의 스코프.** 갱신마다 청한 스코프(`scope=` 가 없으면 패밀리의 것)를 클라이언트의 지금 `allowed_scopes`(+`openid`)로 거른다 — authorize 와 같은 글자 그대로의 비교이고, CIMD·등록 클라이언트가 같다. 남는 것이 없으면 `invalid_grant`(회전·폐기 없음): 이 grant 로는 낼 것이 없어 클라이언트가 authorize 를 다시 해야 한다(`invalid_scope` 는 패밀리 밖을 청한 때다). 패밀리의 스코프에서 빠진 것이 있으면 줄인 값을 패밀리에 저장하고(`narrow_family`) `auth.scope.narrowed` 를 남긴다 — 허용 목록을 다시 넓혀도 그 grant 는 넓어지지 않는다. `scope=` 로 더 적게 청한 것은 패밀리를 줄이지 않는다.
  - 저장은 상태 백엔드(core.md 「상태 백엔드」 — `KIT_STATE_BACKEND` db·redis·memory)의 `RefreshTokenStore` 하나다. 어느 백엔드든 같은 계약(재사용 감지·다른 클라이언트 거부·만료·동시 회전은 하나만 성공)이고 토큰 원문은 저장하지 않는다. db 가 기본이며 지금 동작 그대로다.
  - **회전 유예** `REFRESH_REUSE_GRACE`(초, 기본 0). 0 이면 쓴 토큰의 재전송은 곧바로 재사용이다. 양수면 **회전한 시각부터 그 초 이내(경계 포함)** 에 같은 옛 토큰이 다시 오고 후속 토큰이 아직 쓰이지 않았을 때(네트워크 재시도 대비)는 재사용이 아니다 — 새 액세스 토큰과 **같은 후속 리프레시 토큰**을 돌려주고, 보안 기록·패밀리 폐기는 없다. 그 밖(유예 밖, 후속 토큰이 이미 쓰임, **그 패밀리의 클라이언트가 아닌 쪽이 냄**)은 재사용이라 패밀리 전체 폐기 + 보안 기록이다(유예 0 과 같다). 유예 안 재전송도 `resource` 규칙은 그대로다 — 다른 값은 `invalid_target`(폐기 없음), 생략하면 같은 후속 토큰.
  - 유예가 켜진 발급자에서 후속 토큰의 값은 옛 토큰에서 서버 비밀(HMAC)로 정해진다(저장은 해시만이라 같은 값을 다시 줄 방법이 이것뿐이다). 유예를 켜기 전에 만든 후속 토큰은 정해진 값이 아니라 유예 재전송이 되지 않는다.

### 회수

`GrantVersion(user, client, tenant, version)`. 발급은 그 행을 `SELECT … FOR UPDATE` 로 잠그고 판을 `gv` 에 넣는다. 회수(`issuer.revoke_grants`)는 같은 행을 잠가 `version += 1` 하고 리프레시 패밀리를 폐기한다.
자원 서버 검사(`register_check`)는 키트가 발급한 토큰의 `gv` 가 현재 판과 다르거나 클라이언트가 꺼졌으면 `revoked` 로 거부한다 — 시각 비교가 없어 같은 초의 발급·회수에도 빈틈이 없다.

| 사건 | 회수 범위 |
|---|---|
| 동의 철회 | (사용자, 클라이언트, 테넌트) |
| 멤버십이 `active` 가 아니게 됨 | (사용자, 테넌트) |
| 사용자 비활성 | 사용자 |
| 클라이언트 끄기(`active=False`) | 클라이언트 |
| 리프레시 재사용 | 그 패밀리만(`gv` 는 그대로) |
| 인가 코드 재사용 | (사용자, 클라이언트, 테넌트) |

### 데이터 모델(인가 서버)

| 모델 | 필드 |
|---|---|
| `OAuthClient` | `client_id`(≤512, CIMD 는 주소), `name`, `secret_hash`, `type`(`confidential`·`public`), `redirect_uris`, `allowed_scopes`, `metadata_url`·`metadata_expires_at`(CIMD), `first_party`, `id_token_signed_response_alg`, `active`, `created_at` |
| `AuthorizationCode` | `code_hash`, `client`, `user`, `tenant`, `redirect_uri`, `scope`, `resource`, `nonce`, `code_challenge`, `auth_time`, `grant_version`, `expires_at`, `used_at` |
| `Consent` | `user`, `client`, `tenant`, `scopes`, `granted_at`, `revoked_at`. `(user, client, tenant)` 유일 |
| `RefreshTokenFamily` | `client`, `user`, `tenant`, `scope`, `resource`, `auth_time`, `created_at`, `revoked_at`, `revoke_reason` |
| `RefreshToken` | `family`, `token_hash`, `expires_at`, `used_at` |
| `SigningKey` | `kid`, `alg`(`EdDSA`·`RS256`), `private_key_encrypted`, `public_jwk`, `status`(`active`·`retired`·`revoked`), `created_at`, `revoked_at` |
| `GrantVersion` | `user`, `client`, `tenant`, `version`. `(user, client, tenant)` 유일 |

자원(`resource`)은 모델이 아니라 설정 `RESOURCES` 다.

### 서명 키

알고리즘마다 활성 키 하나(처음 발급할 때 없으면 만든다). `manage.py kit_keys list|rotate <alg>|revoke <kid>`.
`rotate` 는 옛 키를 `retired` 로 JWKS 에 남겨 옛 토큰이 만료까지 통한다. `revoke` 는 JWKS 에서 즉시 빼고 그 `kid` 로 서명한 토큰을 다음 요청부터 거부한다(키트 안 자원 서버는 유예 0, 외부 자원 서버는 JWKS 캐시만큼). 변경 기록 `auth.key.revoked`.

### 클라이언트 관리

`manage.py kit_clients list|add <client_id> --redirect-uri … [--scope …] [--confidential] [--first-party]|allow-scope <client_id> <scope>…|disable <client_id>`. 기밀 클라이언트 비밀은 `add` 때 한 번만 출력하고 해시로 저장한다. `allow-scope` 는 CIMD 행(`metadata_url` 있음)을 거부한다 — 그 행은 `CIMD_SCOPES` 를 따른다.

자원 서버의 서비스 클라이언트는 `federated` 하위 명령이다(「자원 서버 — 서비스 클라이언트 관리」의 서비스 함수를 그대로 부른다):
`kit_clients federated add <iss> <client_id> <role> [--tenant <slug>] [--name <이름>]|remove-role <iss> <client_id> <role> [--tenant <slug>]|disable <iss> <client_id>|enable <iss> <client_id>|list [--iss <iss>]`. `--tenant` 를 생략하면 단일 테넌트 모드의 기본 테넌트이고 다중 모드에서는 오류다. 거부는 `CommandError`(종료 코드 1). 바뀐 것이 없는 호출은 `added`·`removed-role`·`disabled`·`enabled` 대신 `unchanged <iss> <client_id>[ <role>]` 를 찍는다.

### CIMD

OAuth Client ID Metadata Document. `CIMD: True` 면 `client_id` 가 `https://` 주소인 요청은 그 주소의 문서로 공개 클라이언트(`OAuthClient`, `allowed_scopes = CIMD_SCOPES`, 제3자)를 만든다/고친다. 문서는 `Cache-Control: max-age`(최대 24시간)만큼 다시 받지 않는다.

**스코프 축소**(RFC 6749 3.3). CIMD 클라이언트의 authorize 는 청한 스코프와 `allowed_scopes`(+`openid`)의 **교집합**으로 줄여 발급한다. 교집합이 비면 `invalid_scope`. 동의 화면·기억하는 동의·인가 코드·토큰 응답의 `scope`·액세스 토큰은 모두 줄인 목록이다. 리프레시는 줄인 목록 안에서만 청할 수 있다(밖이면 `invalid_scope`). 줄였으면 코드를 낼 때마다 `auth.scope.narrowed` 를 남긴다. 등록한 클라이언트(`OAuthClient` 를 직접 만든 것)는 authorize 에서 줄이지 않는다. 갱신 때의 축소는 둘 다 한다(「갱신 때의 스코프」).

**`CIMD_SCOPES` 의 꼴.** 스코프 패턴 또는 `openid` 의 목록이다(`kit_auth.E014`). 점검을 지나지 않은 값도 닫는다: 목록이 아닌 값(문자열 하나·객체 포함)은 빈 목록이고 — 문자열을 글자로 펼치면 `*` 하나가 전부를 연다 — 목록 안의 그 꼴이 아닌 원소는 버린다. CIMD 행의 `allowed_scopes` 는 문서 캐시 동안에도 지금 설정을 따른다. 이미 낸 리프레시 토큰은 갱신 때 지금 허용 목록으로 줄인다(「갱신 때의 스코프」). 동의 기록과 이미 낸 인가 코드·액세스 토큰(만료까지)은 바꾸지 않는다.

**`scope` 없는 요청**은 `SCOPES` 가 비어도 `invalid_scope` 다. `allowed_scopes` 를 기본값으로 채우지 않는다(RFC 6749 3.3 은 둘 다 허용) — 청하지 않은 클라이언트에게 허용 목록 전체를 주게 되고, 이것이 문제 되는 자리는 청할 목록을 알리지 않은 설정(`SCOPES` 빔)이라 설정에서 고친다: 기동 경고 `kit_auth.W008`.

받기(`cimd.SafeFetcher` — 관문 `core.outbound.public(Limits.METADATA)`, core.md 「안전한 외부 HTTP」) — 단계와 거부 사유:

| 검사 | 사유 |
|---|---|
| `https`·포트 443·표준 호스트 문법, 사용자 정보 없음 | `url` |
| 이름 해석(한 번, 그 IP 로 연결 — DNS 재결속 방지) | `dns` |
| 해석한 주소가 모두 허용 계열(사설·루프백·링크 로컬·CGNAT·ULA·미지정·멀티캐스트·NAT64·6to4·Teredo·IPv4 호환 거부, IPv4 매핑은 풀어 판정) | `address` |
| 연결 3초·전체 5초(이름 해석·연결·TLS·헤더·본문 전체. 해석은 공유 해석 풀에서 남은 시간만 기다리고(풀 포화도 `timeout`), 받기마다 소켓 한도를 남은 시간으로 줄인다) | `timeout`(연결 실패는 `connect`) |
| 압축 응답 거부(`Accept-Encoding: identity` 를 보낸다) | `encoding` |
| 리다이렉트는 단계마다 위 검사를 다시, 최대 3단계 | `redirects` |
| 200 | `status` |
| `Content-Type: application/json` | `content_type` |
| 본문 64KB 이하 | `too_large` |
| JSON 객체 | `json` |
| 문서 `client_id` 가 주소와 같음 | `client_id` |
| `redirect_uris` 가 비지 않은 https 목록 | `redirect_uris` |
| `token_endpoint_auth_method` 가 없거나 `none` | `auth_method` |
| 새 주소인데 CIMD 행이 `CIMD_MAX_CLIENTS` 에 닿음(아래 「행」) | `capacity` |

거부는 보안 기록 `auth.cimd.rejected`(`meta.reason`, `meta.client_id`)를 남기고 authorize 는 400 `invalid_client`.

행: 문서를 받지 못한 주소로는 `OAuthClient` 행을 만들지 않는다. 받은 CIMD 행은 `CIMD_MAX_CLIENTS`(기본 1000)까지. 상한에 닿으면
문서 캐시가 지났고 동의·리프레시 패밀리·인가 코드가 없는 CIMD 행을 지운 뒤 다시 세고, 그래도 차 있으면 새 주소를 사유 `capacity` 로 거부한다
(이미 있는 행의 문서 갱신은 상한과 무관). 세기와 만들기 사이에 잠금이 없어 동시 요청이 상한을 조금 넘을 수 있다 — 상한은 대략치다.

### 시험 도구(인가 서버)

`sandcorp_kit.auth.testing`:

- `install_test_keys()` — 고정 Ed25519(`kit-test-ed25519-1`)·RSA(`kit-test-rsa-1`) 키를 활성 키로 넣는다(키 생성 CPU 없음).
- `pkce_pair(verifier=None)` — `(verifier, S256 challenge)`.
- `recorded_cimd(path, address=)` — 녹화한 CIMD 문서(`spec/vectors/auth/cimd/*.json`)를 재생하는 `SafeFetcher`. `cimd.use_fetcher(…)` 로 꽂는다. 관문 검사는 실제 그대로(`FakeNetwork`). 직접 만들 때는 `cimd.SafeFetcher(FakeNetwork(...).public())`.

## 세션 경계

- 세션 쿠키 기반 쓰기(POST·PUT·PATCH·DELETE)는 Django CSRF 필수. `GET csrf/` 가 `csrftoken` 쿠키를 준다.
- `Authorization: Bearer` 만 온 요청은 CSRF 면제. 세션 쿠키와 Bearer 가 함께 오면 400 `ambiguous_credentials`(보안 기록).
  미들웨어 `sandcorp_kit.auth.middleware.CredentialBoundary` 를 `SessionMiddleware`·`CsrfViewMiddleware` 앞에 둔다.
  `AUTH["PROTECTED_PATHS"]` 가 있으면 이 두 규칙(CSRF 면제·400)은 보호 경로에서만 건다 — 밖의 Bearer 는 읽지 않으므로 없는 것과 같다(「자원 서버」 보호 경로).
- 쿠키 `Secure`·`HttpOnly`·`SameSite=Lax`. 시스템 검사 `kit_auth.W002`–`W005` 가 쿠키(`HttpOnly`·`SameSite`)·CSRF·미들웨어 순서를 본다. 세션 쿠키 `Secure` 경고 `kit_auth.W001` 은 **배포 점검(`check --deploy`) 전용**이다 — HTTP 로 개발하는 앱의 일반 `check --fail-level WARNING` 은 이 경고로 실패하지 않는다. `SESSION_COOKIE_SECURE=True` 면 어느 쪽도 없다.

## 이벤트

| 이벤트 | 기록 |
|---|---|
| `auth.login.succeeded` | 변경 기록(대상 `user`) |
| `auth.login.failed` | 보안 기록, `meta.reason` = `bad_password`·`bad_totp`·`locked`(`meta.username`), 소셜은 `social_<단계>`·`not_linked`·`same_email`·`inactive`(`meta.provider`) |
| `auth.password.changed`·`auth.password.reset` | 변경 기록(대상 `user`) |
| `auth.refresh.revoked` | 변경 기록(대상 `user`), 비밀번호가 바뀌어 리프레시 패밀리 폐기. `meta.reason`=`password_changed`, `meta.families`=폐기 수 |
| `auth.totp.enabled`·`auth.totp.disabled` | 변경 기록(대상 `user`). 확인된 TOTP 위에 다시 설정해 꺼지면 `auth.totp.disabled` 에 `meta.reason` = `reset` |
| `auth.identity.linked`·`auth.identity.unlinked` | 변경 기록(대상 `user`, `meta.provider`) |
| `auth.identity.link_refused` | 보안 기록, `meta.reason` = `in_use`·`issuer_changed`·`not_allowed`(`ALLOW_SOCIAL_LOGIN` 거부)·`link_disabled`(`social_router(link=False)`) |
| `auth.token.rejected` | 보안 기록, `meta.reason` = 「토큰 검증」 표의 사유, `unmapped_subject`·`inactive_user`·`unknown_client`·`revoked` |
| `auth.token.reuse_detected` | 보안 기록, `meta.reason` = `refresh_reuse`(`meta.client_id`, `meta.family`) |
| `auth.token.rotation_undone` | 보안 기록, `meta.reason` = `rotation_undone`(`meta.family`) — redis·memory 에서 응답을 못 낸 회전을 되돌렸다(「상태 백엔드」 「회전과 DB 트랜잭션」). 토큰·해시는 담지 않는다 |
| `auth.consent.granted`·`auth.consent.revoked` | 변경 기록(대상 `consent`, `changes.scopes`, `meta.client_id`) |
| `auth.scope.narrowed` | 변경 기록(대상 `client`, `changes.scopes` = [청한 것, 발급한 것], `meta.client_id`). 청한 것은 앞 50개, 이름마다 100자까지 |
| `auth.key.revoked` | 변경 기록(대상 `signingkey` kid, `meta.alg`) |
| `auth.cimd.rejected` | 보안 기록, `meta.reason` = 「CIMD」 표의 사유(`meta.client_id`) |

## HTTP

`spec/openapi/auth.yaml`. 데모는 `/kit/auth/` 아래, 인가 서버는 사이트 뿌리(`/oauth/…`, `/.well-known/…`).

## 데모

- 원장이 CSRF 를 검사하는 브라우저로 `GET csrf/` → `POST login/` → 예약 PATCH(CSRF 토큰 없으면 403) → `POST logout/`.
- 원장이 네이버 계정을 잇고(최근 인증) 다른 기기에서 네이버로 로그인해 예약 목록을 본다. 연결 전 네이버 로그인은 `identity_not_linked`, 끊기는 CSRF 가 있어야 한다.
- 본사 IdP(가상, `https://idp.academy.test`, 테넌트 클레임 `academy`) 토큰으로 강사 앱이 예약 목록을 본다. 토큰에 없는 `booking.update` 는 역할에 있어도 403, 다른 학원을 고르면 400. 정산 봇(클라이언트 토큰)은 `viewer` 를 배정받은 뒤에야 목록을 본다. 지난 토큰은 401 과 `WWW-Authenticate`.
- 비밀번호를 잊으면 `POST password/reset/` → 메일(데모 설정은 콘솔 백엔드)의 링크 토큰으로 재설정 → 옛 세션 끊김.
- 학원 앱(`partner-app`, `kit_clients add` 로 등록한 제3자 공개 클라이언트)이 원장 로그인 → 동의 → 코드 → 토큰(`resource=https://api.academy.test/api`)으로 예약 목록을 본다. 토큰에 없는 쓰기는 403, 리프레시는 회전, 원장이 동의를 철회하면 옛 토큰·새 토큰 모두 바로 401.
