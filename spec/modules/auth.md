# auth — 로그인·소셜·토큰

의존: core, audit, perm. 명세 원본은 `docs/design.md` §4 M2. extras `[auth]`(pyjwt[crypto]).

## 설정

```python
SANDCORP_KIT["AUTH"] = {
    "MODES": ["session"],                 # session · authorization_server · resource_server
    "LOCK_FAILURES": 5, "LOCK_WINDOW": 900,   # 실패 잠금(회/초)
    "RECENT_AUTH": 600,                   # 최근 인증(초)
    "RESET_TTL": 1800,                    # 재설정 링크(초)
    "RESET_URL": "https://<관리자 주소>/password/reset",
    "TOTP_ISSUER": "<서비스 이름>",
    "KEY_ENCRYPTION_KEY": "<환경변수에서>",  # TOTP 비밀·서명 개인키 암호화
    "PROVIDERS": {                        # 소셜 — google·kakao·naver
        "kakao": {"client_id": "...", "client_secret": "...", "redirect_uri": "(선택)"},
    },
    "ON_FIRST_SOCIAL_LOGIN": "app.auth.first_login",  # (선택) profile -> user | None
    "HTTP_TRANSPORT": "(선택) 바깥 HTTP 전송 함수 경로",
    "TRUSTED_ISSUERS": [                  # 자원 서버 — 받는 외부 issuer 허용 목록
        {"iss": "https://idp.example", "jwks_uri": "https://idp.example/jwks.json",
         "audience": "https://api.example/api", "tenant_claim": "tenant",
         "algorithms": ["EdDSA", "RS256"], "typ": "at+jwt"},   # 뒤 둘은 기본값
    ],
    "ON_FIRST_FEDERATED_LOGIN": "app.auth.first_federated",  # (선택) access -> user | None
}
```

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
| TOTP | 확인된 TOTP 가 있는 사용자는 비밀번호 단계가 `{"status": "totp_required"}` 를 내고 세션에 대기 표시만 남긴다(로그인 아님, `TOTP_PENDING_TTL` 300초). 코드 단계가 틀리면 실패로 센다. |
| 성공 | `django.contrib.auth.login` — 세션 ID 재발급(세션 고정 방지), 최근 인증 시각 기록. |
| 로그아웃 | POST 만(GET 405), CSRF 검사, 세션 삭제. |

### TOTP

RFC 6238: HMAC-SHA-1, 30초 칸, 6자리. 공유 비밀은 20바이트 base32(채움 `=` 없음). 지금 칸과 앞뒤 한 칸까지 받고,
받은 칸 번호를 `last_step` 에 두어 **같은 칸 이하의 코드는 다시 받지 않는다**(재생 방지). 켜기는 최근 인증 뒤
`POST totp/`(비밀·`otpauth://` URI, 확인 전) → `POST totp/confirm/` 코드로 확인. 끄기(`DELETE totp/`)는 최근 인증.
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
  `sandcorp_kit.auth.signals.password_changed(user)` — 인가 서버가 리프레시 패밀리를 폐기한다.

## 소셜 로그인

authkit `login` 이식. 제공자마다 기능을 선언한다(`ProviderCaps(oidc, pkce, nonce)`).

| 제공자 | 기능 | 신원(`provider_sub`) | 검증 |
|---|---|---|---|
| `google` | OIDC·PKCE S256·nonce | ID 토큰 `sub` | ID 토큰 RS256(JWKS `kid`), `iss` ∈ {`https://accounts.google.com`, `accounts.google.com`}, `aud` = `client_id`(목록이면 `azp` 도), `azp` 있으면 `client_id`, `exp`(30초 여유), `nonce` 상수 시간 비교 |
| `kakao` | OAuth 2.0·PKCE S256 | `GET /v2/user/me` 의 `id`(정수) | 프로필 200·`id` 정수. 이메일 확인 = `is_email_valid` ∧ `is_email_verified` |
| `naver` | OAuth 2.0(state 만) | `GET /v1/nid/me` 의 `response.id` | `resultcode` = `"00"`·`response.id`. 이메일 확인 정보가 없어 `email_verified` 는 거짓. 토큰 요청에 `state` 를 함께 보낸다 |

- 시작: 새 `state`(·PKCE 검증자·`nonce`)를 세션에 한 칸 둔다(새 시도가 옛 시도를 지운다). 연결(`intent=link`)은 로그인·최근 인증이 먼저.
- 콜백 순서: 시도를 꺼낸다(뒤가 실패해도 사라진다) → 제공자·`state` → 600초 → `error` → `code` → 토큰 교환(`client_secret_post`, 200·JSON·`access_token`·`token_type` Bearer, 64KB·5초) → ID 토큰 또는 프로필 API.
- 거부는 400 `social_login_failed`, `reason` 은 단계 이름(`config`·`state`·`expired`·`denied`·`exchange`·`token`·`profile`). 보안 기록 `auth.login.failed`, `meta.reason` = `social_<단계>`.
- 로그인: `(provider, provider_sub)` 로 연결된 사용자 → 세션 로그인과 같은 길(TOTP 가 켜졌으면 그 단계, `auth.login.succeeded` `meta.method` = `social:<제공자>`). 연결이 없으면 `ON_FIRST_SOCIAL_LOGIN(profile)` — 없거나 `None` 이면 401 `identity_not_linked`(보안 기록 `not_linked`, 같은 이메일 사용자가 있으면 `same_email`). 자동 병합 없음. 비활성 사용자는 `inactive`.
- `next`: 같은 호스트 상대 주소만 받고 콜백 뒤 302. 아니면 JSON.

### 외부 신원

`ExternalIdentity(user, provider, provider_sub, email, email_verified, display_name, linked_at)`, `(provider, provider_sub)` 유일.

- 연결: 최근 인증. 다른 사용자에 이미 연결된 신원이면 409 `identity_in_use`(보안 기록 `auth.identity.link_refused`). 같은 사용자면 그대로.
- 해제: 최근 인증. 비밀번호가 없는(`has_usable_password()` 거짓) 사용자의 마지막 신원은 409 `last_identity`. 남의 신원은 404.

### 바깥 호출

`sandcorp_kit.auth.outbound` — 전송 함수 하나(`Outbound` → `Reply`). 기본은 `urllib`(리다이렉트 따라가지 않음). JWKS 는 `jwks.JwksCache`(authkit J1–J5: TTL 600초, 모르는 `kid` 재조회 60초에 한 번, 실패 중 옛 키 유지, RS256·EdDSA 키만).

### 시험 도구

`sandcorp_kit.auth.testing.FakeProviders(recorded_dir, clients)` — `use_transport(fakes)` 로 꽂는 가짜 구글·카카오·네이버. `spec/vectors/auth/recorded/<제공자>/` 의 공식 문서 예시 응답을 재생하고, 코드 1회·클라이언트·`redirect_uri`·PKCE 를 검사한다. 구글 ID 토큰은 시험 고정 RSA 키로 서명. 모르는 주소는 `OSError`(실네트워크 없음). 실제 개발자 앱 로그인은 L03.

## 자원 서버

외부 issuer(또는 K10 키트 자신)가 발급한 액세스 토큰(RFC 9068 `at+jwt`)으로 API 를 부른다. authkit `tokens`·`resource`·`django` 이식.

### 토큰 검증

`sandcorp_kit.auth.tokens.validate_access_token(token, audience=None)` → `AccessToken` 또는 `TokenRejected(reason)`. 순서와 `reason`:

| 단계 | 거부 `reason` |
|---|---|
| JWT 모양 | `malformed` |
| 서명 안 된 `iss` 가 `TRUSTED_ISSUERS` 에 있음(문자열 정확히 같음). 허용 목록 밖 issuer 의 JWKS 는 받지 않는다 | `untrusted_issuer` |
| 헤더 `typ` = `at+jwt`(`application/` 접두 허용, 대소문자 무시). ID 토큰(`JWT`)은 거부 | `typ` |
| 헤더 `alg` 가 issuer 의 `algorithms` 안, `kid` 있음(`HS256`·`none` 거부) | `alg` |
| JWKS 에 `kid` 가 있고 키 종류가 `alg` 와 맞음(모르는 `kid` 는 60초에 한 번 재조회) | `unknown_kid` |
| 서명 | `signature` |
| 필수 클레임 `iss sub aud exp iat jti client_id`, 타입(`scope` 는 공백 구분 문자열, 테넌트 클레임은 문자열) | `claims` |
| `aud` 가 issuer 의 `audience`(또는 인자 `audience`)와 문자열로 정확히 같음(목록 `aud` 거부) | `audience` |
| `exp` + 30초 여유 | `expired` |
| 등록 검사 `register_check(fn)`(K10 회수 키 등) | 검사가 정한다 |

`sub` = `client_id` 면 사람 없는 클라이언트 토큰이다(`client_credentials`).

### 주체

`BearerMiddleware` 를 `AuthenticationMiddleware` 뒤, `TenantMiddleware` 앞에 둔다. `Authorization: Bearer` 가 없으면 아무것도 하지 않는다.

- 거부는 401 `invalid_token` + `WWW-Authenticate: Bearer error="invalid_token", resource_metadata="<보호 자원 메타데이터 주소>"`, 보안 기록 `auth.token.rejected`(`meta.reason`). 토큰 값은 기록·응답에 남기지 않는다.
- 사람 토큰: `FederatedSubject(iss, sub)` → 사용자. 다른 issuer 의 같은 `sub` 는 다른 사람. 매핑이 없으면 `ON_FIRST_FEDERATED_LOGIN(access)`(없거나 `None` 이면 `unmapped_subject`), 비활성 사용자는 `inactive_user`.
  주체는 `iss`·`sub` 그대로, `kind=user`, `via=api`, 실효 스코프 = 토큰 스코프 ∩ 문맥 테넌트 역할(`delegated_scopes`). 멤버십이 없거나 활성이 아니면 403 `tenant_forbidden`.
- 클라이언트 토큰: `FederatedClient(iss, client_id, active)` → `kind=client`, 실효 스코프 = 토큰 스코프 ∩ 그 테넌트의 `ClientRoleAssignment` 역할 스코프(배정 없으면 빈 집합). 등록 안 됐거나 꺼진 클라이언트는 `unknown_client`.
- 테넌트 클레임(issuer 의 `tenant_claim`)은 해석기 `from_token_claim` 의 후보다. 헤더·서브도메인과 다르면 core 「테넌트 해석」대로 400.

### 데이터 모델

| 모델 | 필드 |
|---|---|
| `FederatedSubject` | `iss`, `sub`, `user`, `created_at`. `(iss, sub)` 유일 |
| `FederatedClient` | `iss`, `client_id`, `name`, `active`. `(iss, client_id)` 유일 |
| `ClientRoleAssignment` | `client`, `tenant`, `role`(`kit_perm.Role`), `granted_at`. `(client, tenant, role)` 유일 |

### 보호 자원 메타데이터

RFC 9728. `path("", include(resource_urls()))` 가 `/.well-known/oauth-protected-resource[/<경로>]` 를 연다. 자원은 `TRUSTED_ISSUERS[*].audience`, 경로는 그 주소의 경로 부분이다.
응답: `resource`, `authorization_servers`(그 자원을 audience 로 둔 issuer 들), `bearer_methods_supported: ["header"]`. 없는 자원은 404.

### 시험 도구(자원 서버)

`sandcorp_kit.auth.testing.FakeIssuer(iss, jwks_uri, audience=, tenant_claim=)` — Ed25519 키로 `token(sub, scope=, client_id=, tenant=, typ=, lifetime=, **덮어쓰기)` 을 서명하고 `jwks_uri` 를 내주는 전송 함수. `rotate()` 는 키를 바꾸고, `serving = False` 면 JWKS 가 내려간다.

## 세션 경계

- 세션 쿠키 기반 쓰기(POST·PUT·PATCH·DELETE)는 Django CSRF 필수. `GET csrf/` 가 `csrftoken` 쿠키를 준다.
- `Authorization: Bearer` 만 온 요청은 CSRF 면제. 세션 쿠키와 Bearer 가 함께 오면 400 `ambiguous_credentials`(보안 기록).
  미들웨어 `sandcorp_kit.auth.middleware.CredentialBoundary` 를 `SessionMiddleware`·`CsrfViewMiddleware` 앞에 둔다.
- 쿠키 `Secure`·`HttpOnly`·`SameSite=Lax`. 시스템 검사 `kit_auth.W001`–`W005` 가 쿠키·CSRF·미들웨어 순서를 본다.

## 이벤트

| 이벤트 | 기록 |
|---|---|
| `auth.login.succeeded` | 변경 기록(대상 `user`) |
| `auth.login.failed` | 보안 기록, `meta.reason` = `bad_password`·`bad_totp`·`locked`(`meta.username`), 소셜은 `social_<단계>`·`not_linked`·`same_email`·`inactive`(`meta.provider`) |
| `auth.password.changed`·`auth.password.reset` | 변경 기록(대상 `user`) |
| `auth.totp.enabled`·`auth.totp.disabled` | 변경 기록(대상 `user`) |
| `auth.identity.linked`·`auth.identity.unlinked` | 변경 기록(대상 `user`, `meta.provider`) |
| `auth.identity.link_refused` | 보안 기록, `meta.reason` = `in_use` |
| `auth.token.rejected` | 보안 기록, `meta.reason` = 「토큰 검증」 표의 사유, `unmapped_subject`·`inactive_user`·`unknown_client` |

## HTTP

`spec/openapi/auth.yaml`. 데모는 `/kit/auth/` 아래.

## 데모

- 원장이 CSRF 를 검사하는 브라우저로 `GET csrf/` → `POST login/` → 예약 PATCH(CSRF 토큰 없으면 403) → `POST logout/`.
- 원장이 네이버 계정을 잇고(최근 인증) 다른 기기에서 네이버로 로그인해 예약 목록을 본다. 연결 전 네이버 로그인은 `identity_not_linked`, 끊기는 CSRF 가 있어야 한다.
- 본사 IdP(가상, `https://idp.academy.test`, 테넌트 클레임 `academy`) 토큰으로 강사 앱이 예약 목록을 본다. 토큰에 없는 `booking.update` 는 역할에 있어도 403, 다른 학원을 고르면 400. 정산 봇(클라이언트 토큰)은 `viewer` 를 배정받은 뒤에야 목록을 본다. 지난 토큰은 401 과 `WWW-Authenticate`.
- 비밀번호를 잊으면 `POST password/reset/` → 메일(데모 설정은 콘솔 백엔드)의 링크 토큰으로 재설정 → 옛 세션 끊김.
