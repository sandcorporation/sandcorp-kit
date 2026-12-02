# sandcorp-kit (Django)

Python 배포물 `sandcorp-kit`. 모듈은 `src/sandcorp_kit/<모듈>/`, 데모 프로젝트(booking-settlement)는 `example/`.

```sh
uv sync
KIT_ALLOW_FAKE=1 uv run python example/manage.py runserver   # GET /healthz — AI·알림 fake(개발)
```

시험: `uv run pytest`. 린트: `uv run ruff check . && uv run mypy`.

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
