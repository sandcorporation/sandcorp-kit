# sandcorp-kit (Django)

Python 배포물 `sandcorp-kit`. 모듈은 `src/sandcorp_kit/<모듈>/`, 데모 프로젝트(booking-settlement)는 `example/`.

```sh
uv sync
KIT_ALLOW_FAKE=1 uv run python example/manage.py runserver   # GET /healthz — AI·알림 fake(개발)
```

시험: `uv run pytest`. 린트: `uv run ruff check . && uv run mypy`.

## 관리 명령

| 명령 | 하는 일 |
|---|---|
| `kit_clients list\|add\|allow-scope\|disable` | 인가 서버 클라이언트(`OAuthClient`) |
| `kit_clients federated add <iss> <client_id> <role> [--tenant <slug>]` | 자원 서버: 서비스 클라이언트 등록·역할 배정 |
| `kit_clients federated remove-role <iss> <client_id> <role> [--tenant <slug>]` | 역할 해제 |
| `kit_clients federated disable\|enable <iss> <client_id>` | 끄기·켜기 |
| `kit_clients federated list [--iss <iss>]` | 목록 |

## SQLite

SQLite 는 개발·단위 시험 전용이다(운영 지원 DB 아님, 경합 결과를 약속하지 않는다). 파일 SQLite 로 여러 요청을 받는 개발 서버라면 트랜잭션을 IMMEDIATE 로 연다.

```python
DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": "dev.sqlite3",
        "OPTIONS": {"transaction_mode": "IMMEDIATE", "timeout": 20},  # Django 5.1+
    }
}
```

키트에는 읽은 뒤 쓰는 자리(감사 사슬 머리 `audit.chain._lock_head`, `get_or_create`, 멱등 키 확인 뒤 저장 등)가 있다. 기본 DEFERRED 트랜잭션에서는 동시 요청이 읽기 잠금을 쓰기 잠금으로 올릴 때 `database is locked`(SQLITE_BUSY)를 `timeout` 을 기다리지 않고 바로 받아 500 이 난다. IMMEDIATE 는 트랜잭션 시작에서 쓰기 잠금을 잡으므로 다른 요청은 `timeout` 초까지 기다린다.

## 소셜 로그인 설정 (`SANDCORP_KIT["AUTH"]`)

| 키 | 값 |
|---|---|
| `PROVIDERS["google" \| "kakao" \| "naver"]` | `{"client_id", "client_secret", "redirect_uri"(선택)}` |
| `PROVIDERS[<이름>]` (OIDC) | `{"type": "oidc", "issuer", "client_id", "client_secret", "authorize_url"·"token_url"·"jwks_uri"(선택 — 없으면 발견 문서), "scope"(기본 `openid`), "id_token_alg"(`RS256`·`EdDSA`), "redirect_uri"(선택)}` |
| `ON_FIRST_SOCIAL_LOGIN` | `profile -> user \| None` — 연결이 없을 때 가입 정책 |
| `ALLOW_SOCIAL_LOGIN` | `profile -> bool` — 로그인마다. `profile.issuer`·`profile.sub` 로 판정, `True` 만 들인다 |

시작 주소는 `GET /<마운트>/social/<이름>/start/?next=…`. 자세한 규약은 `spec/modules/auth.md`.

## 자원 서버 설정 (`SANDCORP_KIT["AUTH"]`)

| 키 | 값 |
|---|---|
| `TRUSTED_ISSUERS[i]["scopes_supported"]` | 보호 자원 메타데이터·401 챌린지에 알리는 발급자 쪽 스코프 이름 목록(선택) |
| `ALLOW_FEDERATED_USER` | `access -> bool` — 외부 발급자의 사람 토큰마다. `True` 만 들이고 아니면 403 |
