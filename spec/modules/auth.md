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

## 세션 경계

- 세션 쿠키 기반 쓰기(POST·PUT·PATCH·DELETE)는 Django CSRF 필수. `GET csrf/` 가 `csrftoken` 쿠키를 준다.
- `Authorization: Bearer` 만 온 요청은 CSRF 면제. 세션 쿠키와 Bearer 가 함께 오면 400 `ambiguous_credentials`(보안 기록).
  미들웨어 `sandcorp_kit.auth.middleware.CredentialBoundary` 를 `SessionMiddleware`·`CsrfViewMiddleware` 앞에 둔다.
- 쿠키 `Secure`·`HttpOnly`·`SameSite=Lax`. 시스템 검사 `kit_auth.W001`–`W005` 가 쿠키·CSRF·미들웨어 순서를 본다.

## 이벤트

| 이벤트 | 기록 |
|---|---|
| `auth.login.succeeded` | 변경 기록(대상 `user`) |
| `auth.login.failed` | 보안 기록, `meta.reason` = `bad_password`·`bad_totp`·`locked`, `meta.username` |
| `auth.password.changed`·`auth.password.reset` | 변경 기록(대상 `user`) |
| `auth.totp.enabled`·`auth.totp.disabled` | 변경 기록(대상 `user`) |

## HTTP

`spec/openapi/auth.yaml`. 데모는 `/kit/auth/` 아래.

## 데모

- 원장이 CSRF 를 검사하는 브라우저로 `GET csrf/` → `POST login/` → 예약 PATCH(CSRF 토큰 없으면 403) → `POST logout/`.
- 비밀번호를 잊으면 `POST password/reset/` → 메일(데모 설정은 콘솔 백엔드)의 링크 토큰으로 재설정 → 옛 세션 끊김.
