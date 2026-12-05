# sandcorp-kit (Django)

Python 배포물 `sandcorp-kit`. 모듈은 `src/sandcorp_kit/<모듈>/`, 데모 프로젝트(booking-settlement)는 `example/`.

```sh
uv sync
KIT_ALLOW_FAKE=1 uv run python example/manage.py runserver   # GET /healthz — AI·알림 fake(개발)
```

시험: `uv run pytest`. 린트: `uv run ruff check . && uv run mypy`.

## HTTP (django-ninja)

extra `ninja` 를 깔고 앱의 `NinjaAPI` 에 모듈 Router 를 붙인다. 규약은 `spec/modules/core.md` 「HTTP(django-ninja)」.

```python
from sandcorp_kit.audit.http import router as audit_router
from sandcorp_kit.core.api import install

api = NinjaAPI()
install(api)  # 빠뜨리면 kit_core.E191
api.add_router("kit/audit/", audit_router(current_principal))
urlpatterns = [..., path("", api.urls)]  # 뿌리 마운트는 앱 URL 뒤
```

| 모듈 | 붙이는 법 |
|---|---|
| `core.http` | `api.add_router("", health_router())`(`/healthz`·`/readyz`) · `api.add_router("kit/ops/", ops_router(current_principal))` |
| `audit.http` | `api.add_router("kit/audit/", router(current_principal))` |
| `auth.http` | `api.add_router("kit/auth/", router())` · `api.add_router("kit/auth/", social_router())`(소셜만 쓰면 뒤 것만) |
| `perm.http` | `api.add_router("kit/perm/", router(current_principal))` |
| `privacy.http` | `api.add_router("kit/privacy/", router(current_principal))` |
| `ai.http` | `api.add_router("kit/ai/", router(current_principal))` |
| `usage.http` | `api.add_router("kit/usage/", router(current_principal))` |
| `storage.http` | `api.add_router("kit/storage/", router(current_principal))` |
| `sheets.http` | `api.add_router("kit/sheets/", router(current_principal))` |
| `inquiry.http` | `api.add_router("kit/inquiry/", router(current_principal))` |
| `commerce.http` | `api.add_router("kit/commerce/", router(current_principal))` |
| `documents.http` | `api.add_router("kit/documents/", router(current_principal))` |
| `payments.http` | `api.add_router("kit/payments/", router(current_principal))` · `api.add_router("kit/payments/webhooks/", webhook_router())` |
| `notify.http` | `api.add_router("kit/notify/webhooks/", webhook_router())` |
| `auth.http`(OAuth) | `api.add_router("", oauth_router())`(인가 서버, extra `auth` 도) · `api.add_router("", resource_router())`(보호 자원 메타데이터) |
| `mcp.http` | `api.add_router("", router())`(`/mcp`) · `api.add_router("", router("mcp/async", asynchronous=True))` |

## 상태 백엔드

리프레시 토큰·이름 붙은 잠금·휘발 캐시를 어디에 둘지 고른다. Django 설정 이름이고 Django `CACHES` 는 따르지 않는다.

| 설정 | 값 | 기본 |
|---|---|---|
| `KIT_STATE_BACKEND` | `db` · `redis` · `memory` | `db` |
| `KIT_STATE_BACKENDS` | `{"refresh" \| "lock" \| "cache": 백엔드}` — 포트별 덮어쓰기 | `{}` |
| `KIT_STATE_REDIS_URL` | `redis://…` — redis 를 고른 포트가 있을 때 | — |
| `KIT_STATE_REDIS_PREFIX` | redis 키 접두 | `kit` |

| | db | redis | memory |
|---|---|---|---|
| 의존 | 없음(마이그레이션도 없음) | `pip install 'sandcorp-kit[redis]'` | 없음 |
| 리프레시 회전 | 토큰 행 `FOR UPDATE` | Lua 스크립트 하나 | 프로세스 잠금 |
| 이름 잠금 | PostgreSQL advisory lock · MySQL `GET_LOCK` | `SET NX PX` + 소유자 Lua 해제 | 프로세스 잠금 |
| 캐시 | 프로세스 안 | Redis | 프로세스 안 |
| 프로세스 둘 이상 | 된다 | 된다 | 시작 때 거절(`DEBUG` 가 아니거나 다중 프로세스 감지) |

명세: `spec/modules/core.md` 「상태 백엔드」.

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
