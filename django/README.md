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

## 공개 데모 배포

예제 앱(`example/`)을 공개 데모 겹침(`ops/django/compose.public.yml`)으로 운영 서버에 올린다. 서버에서는 빌드하지 않고 미리 구운 이미지를 받는다.

```text
main push ─┬─ PR 검사(pr-check.yml)  ─┐
           └─ 데모 이미지(amd64)     ─┴─ production 브랜치 fast-forward ─ production push 를 본 배포 도구가 이미지를 받아 교체
```

| 항목 | 값 |
|---|---|
| 워크플로 | `.github/workflows/demo.yml` — 잡 `check`(PR 검사 호출)·`image`·`promote`·`latest`. 직접 실행(`workflow_dispatch`)도 main 에서 돌린 것만 승격 |
| 이미지 | `ghcr.io/<소유자>/sandcorp-kit-demo` (linux/amd64). 예제 앱 + 그 커밋의 키트 소스(납품 묶음 `demo`) |
| 태그 | `<커밋 sha 40자>` — 검사 전에 올라간다. `latest` — production 이 그 커밋까지 승격된 뒤에만 옮긴다. 배포는 sha 태그로 한다 |
| production | 검사·이미지가 모두 초록일 때만 그 커밋으로 fast-forward(`tools/promote.sh`). 강제 push 는 없고, 갈라지면 실패. 되돌리기는 main 에 되돌림 PR |
| compose | `ops/django/compose.yml` + `compose.public.yml` + `compose.demo.yml`(이미지 pull·빌드 없음·caddy 제외) |
| 포트 | 앱 `127.0.0.1:${KIT_DEMO_PORT:-18700}` → 컨테이너 8000. TLS·도메인은 서버 앞단 프록시 |
| 서비스 | `db`·`migrate`(한 번 돌고 끝)·`app`(프로세스 하나)·`worker`·`watchdog`. minio·caddy 는 올리지 않는다 |
| 초기화 | 매일 04:00 KST — `worker` 의 `demo.public.reset` 이 시드·방문자 테넌트의 데이터를 지우고 시드를 다시 넣는다 |

배포(서버의 저장소 체크아웃에서, `ops/django/.env` 를 채운 뒤):

```sh
ops/django/deploy-demo.sh ghcr.io/<소유자>/sandcorp-kit-demo:<커밋 sha>    # 이미지 참조는 APP_IMAGE 환경 변수로도 줄 수 있다
```

받기 → 데이터베이스 → `migrate`(시드·`kit_check --deploy`·`kit_check --demo`) → `app`·`worker`·`watchdog` 교체 → `/healthz` 확인. 앱이 프로세스 하나(가짜 저장소가 프로세스 메모리)라 겹쳐 띄울 수 없어 교체 중 몇 초는 응답이 없다. 교체 뒤 헬스가 실패하면 앞에 떠 있던 이미지로 되돌린다. 종료 코드 0 완료 · 1 교체 전 실패(서비스 그대로) · 2 되돌림 · 3 되돌리지 못함. 마이그레이션은 되돌리지 않는다.
환경 변수: `KIT_PROJECT`(compose 프로젝트 이름, 기본 `kit-demo`)·`KIT_DEMO_PORT`·`KIT_DEMO_HEALTH`·`KIT_DEMO_WAIT`(헬스 대기 초, 기본 90).

`ops/django/.env` 키(값은 서버에서 만든다):

| 키 | |
|---|---|
| `DJANGO_SECRET_KEY` · `DB_PASSWORD` | 필수. 서버에서 만든 무작위 값 |
| `DB_NAME` · `DB_USER` | 필수(`.env.example` 은 `kit`) |
| `DJANGO_ALLOWED_HOSTS` | 필수. 앞단 프록시가 넘기는 호스트 이름 |
| `DJANGO_BEHIND_PROXY` | 필수, `1` — TLS 를 프록시가 끝낸다 |
| `KIT_ALLOW_FAKE` | 필수, `1` — 외부 효과는 fake 만 |
| `KIT_TRUSTED_PROXIES` | 필수. 프록시가 앱에 보이는 주소(쉼표) — 이 주소가 보낸 `X-Forwarded-For` 만 방문자 IP 로 본다 |
| `KIT_TENANCY` | 선택(기본 `multi`) |
| `DJANGO_HSTS_SECONDS` | 선택 |
| `DEMO_PASSWORD` | 선택. 공용 체험 계정 비밀번호(기본은 공개 값) |
| `KIT_DEMO_PORT` | 선택(기본 18700) |
| `KIT_BACKUP_DIR` | 선택. 감시가 읽는 폴더(데모는 백업이 없다) |

실제 키(`KIT_ENCRYPTION_KEYS`·`KIT_BLIND_INDEX_KEY`)와 저장소 폴더는 공개 겹침이 비운다. 실 키·실 번호가 있으면 `kit_check --demo` 가 올리기를 막는다.
