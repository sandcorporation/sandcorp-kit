# ops — 운영 묶음 (M14)

배포 점검 `kit_check`, 감시 `kit_watchdog`, 백업·복원 점검, 그리고 `ops/` 의 표준 템플릿. 구현은 `core.deploy`·`core.watchdog`, 템플릿은 저장소 `ops/`.

## 설정 점검 — `manage.py kit_check [--health] [--deploy]`

기본(시작 점검)은 [core.md](core.md) 「kit_check」. 이 문서가 더하는 것은 **배포 점검**이다.
`--deploy` 를 줄 때만 돈다(기본 점검에는 섞지 않는다). 구성만 보고 네트워크를 부르지 않는다.
실패는 `배포 <이름>: <메시지>`(종료 1), 경고는 `경고: 배포 <이름>: <메시지>`(종료 코드 그대로).

| 이름 | 실패 | 경고 |
|---|---|---|
| `debug` | `DEBUG` 켜짐 | |
| `secret` | `SECRET_KEY` 가 `django-insecure-` 로 시작·50자 미만·서로 다른 문자 5개 미만 | |
| `allowed_hosts` | 비었거나 `*` | |
| `signing_key` | 어댑터 계정 `OPTIONS.SIGNING_KEY` 가 32자 미만(값은 메시지에 싣지 않는다) | |
| `encryption_key` | `privacy` 앱이 있는데 운영 암호화 키 묶음이 없음(`KitConfigError`) | 개발 키(`DEV_KID`) 사용 |
| `tls` | 세션·CSRF 쿠키 `Secure` 꺼짐, `SECURE_PROXY_SSL_HEADER`·`SECURE_SSL_REDIRECT` 둘 다 없음 | `SECURE_HSTS_SECONDS` 0 |
| `backup` | `SANDCORP_KIT["BACKUP"]` 에 `STATUS_FILE`·`DESTINATION` 이 없음, 로컬 파기 원장 `ROOT` 가 `DESTINATION` 과 겹침 | |

## 공개 데모 점검 — `manage.py kit_check --demo` (K33)

`--demo` 를 줄 때만 돈다. 실패는 `데모 <이름>: <메시지>`(종료 1). 값은 어디에도 싣지 않고 모델·칸·건수만 싣는다.

| 이름 | 실패 |
|---|---|
| `demo_mode` | `DEMO_MODE` 꺼짐 |
| `demo_adapter` | fake 가 아닌 어댑터 바인딩·슬롯 선택(`ADAPTERS`·`SLOTS`) |
| `demo_key` | 어댑터 계정 옵션의 비밀값(`API_KEY`·`SECRET`·`TOKEN`·`PASSWORD` 꼴), `EMAIL_HOST_PASSWORD`, 운영 암호화 키 |
| `demo_provider` | 소셜 로그인 제공자 설정(`AUTH.PROVIDERS`)·fake 가 아닌 AI 경로 |
| `demo_contact` | 저장된 전화번호가 데모 범위(`010-0000-xxxx`) 밖(`PhoneNumber` 판정: 실휴대전화·`050x`·대표번호·국제 표기), 메일이 `example.com` 밖 — 모든 모델의 전화·메일 칸(암호화 칸 포함) |

## 공개 데모 모드 (K33, 데모 앱 `public`)

`SANDCORP_KIT["DEMO_PUBLIC"]`(데모 앱이 환경 변수 `DEMO_PUBLIC=1` 로 켠다 — `DEMO_MODE` 를 함께 켠다)가 있을 때만 켜진다. 키트가 아니라 **데모 앱**(`django/example/public/`)의 몫이다.

| 항목 | 내용 |
|---|---|
| 로그인 | 공용 체험 계정(`owner`·`director`·`teacher`·`viewer`, 비밀번호는 공개 `DEMO_PUBLIC.PASSWORD`)만. 로그인 화면은 계정 버튼만 두고 소셜 버튼·입력칸·가입 링크는 없다 |
| 끈 입구 | `/kit/auth/password*`·`/kit/auth/social/*`·`/kit/auth/signup*`·`/signup`·`/register`·`/oauth/register` → 403 `demo_disabled`. CIMD 는 `AUTH.CIMD_ALLOW`(claude.ai 고정 클라이언트 하나)에 없으면 가져오기 전에 거부(보안 기록 `auth.cimd.rejected`, `reason=not_allowed`) |
| 방문자 테넌트 | 로그인 때 시드 복제 테넌트 `v<무작위>` 를 만들고 서명된 HttpOnly 쿠키 `demo_visitor` 에 담는다(2시간 만료, 동시 200). 해석기 `public.resolver.from_visitor`. 가득 차면 503 `demo_full`(`Retry-After`). 헤더 `X-Tenant` 는 따르지 않는다 |
| 한도(IP 해시당) | 쓰기(POST·PUT·PATCH·DELETE) 분당 30, 업로드 한 개 1MiB·하루 20, PDF 렌더 분당 5. 넘으면 429 `rate_limited` + `Retry-After`(업로드 크기는 400 `upload_rejected`). 카운터는 DB 행(`demo_public.Counter`)이고 IP 는 해시로만 둔다. 신뢰 프록시 밖 `X-Forwarded-For` 는 따르지 않는다(`AUDIT.TRUSTED_PROXIES`) |
| 초기화 | 작업 `demo.public.reset`(`0 4 * * *` Asia/Seoul, `global`): 방문자 테넌트·세션·카운터·저장 파일 바이트를 지우고 시드를 다시 넣는다(**스냅숏 복원이 아니라 재시드**). `demo.public.sweep` 은 10분마다 만료 방문자만 지운다. 공개 모드가 아니면 둘 다 `skipped=not_public` |
| 상태 | `GET /api/demo/status` → `{public, next_reset_at, visitor_expires_at, accounts, password}`(공개 모드 아니면 `{public:false}`). 화면 머리띠가 읽는다 |
| 색인 | `/robots.txt` 전체 차단, 모든 응답에 `X-Robots-Tag: noindex, nofollow`, 화면 `<meta name=robots>` |

가짜 저장소는 프로세스 안 메모리다 — 공개 데모의 앱 프로세스는 **하나**(gunicorn `--workers 1`)로 둔다.

## 설정

```python
SANDCORP_KIT = {
    "BACKUP": {
        "STATUS_FILE": "/backup/status.json",   # 백업 스크립트가 쓰고 감시가 읽는다
        "DESTINATION": "/backup",               # 경로 또는 `scheme://…`(원격은 겹침 검사를 건너뛴다)
    },
    "WATCHDOG": {
        "EMAIL": ["ops@example.com"],           # 운영자 메일(알림 채널 `email`)
        "SMS": [],                              # 운영자 번호(`PhoneNumber` 로 정규화, 채널 `sms`)
        "TENANT": "",                           # 다중 테넌트일 때 알림을 보낼 테넌트 slug
        "STATE_FILE": "/state/watchdog.json",   # 알린 문제의 기록(재시작에도 남는다)
        "INTERVAL": 300,                        # 초
        "RENOTIFY": 3600,                       # 같은 문제를 다시 알리는 간격(초)
        "DISK": {"PATHS": ["/"], "MIN_FREE_PERCENT": 10},
        "BACKUP_MAX_AGE": 93600,                # 초(26시간)
        "JOB_FAILURE_WINDOW": 86400,
    },
}
```

## 감시 — `manage.py kit_watchdog [--once] [--dry-run] [--interval N]`

워커와 **다른 프로세스**(컨테이너)로 돈다. 감시가 멈춰도 `/readyz` 는 바뀌지 않는다(`/readyz` 에 감시 항목이 없다).
한 번의 검사는 아래 문제를 모은다. 문제 키가 감시 상태의 단위다.

| 키 | 조건 |
|---|---|
| `worker_stale` | `WorkerHeartbeat` 가 없거나 90초 넘게 갱신 없음 |
| `disk_low:<경로>` | 여유 공간이 `MIN_FREE_PERCENT` 미만 |
| `backup_missing`·`backup_failed`·`backup_old` | `STATUS_FILE`(`{ok, finished_at}`)이 없음·`ok` 가 거짓·`BACKUP_MAX_AGE` 초과 |
| `outbox_dead` | `Outbox` 의 `dead` 행이 있음 |
| `jobs_failed` | `JOB_FAILURE_WINDOW` 안에 `failed`·`timeout` `JobRun` 이 있음 |
| `payments_unknown`·`messages_unknown` | 미확정(`unknown`) 결제·메시지가 있음(테넌트마다 돌아 센다) |
| `health_down:<자리\|어댑터\|계정>` | 어댑터 health 가 **연속 두 번** `down`(재사용 결과는 세지 않는다). `degraded`·`unknown` 은 알리지 않는다 |

알림 규칙:

- 새 문제는 **한 통**(문제가 여럿이면 한 통에 묶는다)을 보낸다. 같은 문제는 `RENOTIFY` 가 지나야 다시 알린다 — 워커를 멈추고 10분 안에 1통, 이후 30분 동안 추가 0통.
- 해소된 문제는 상태에서 지운다. 다시 생기면 새 문제로 알린다.
- 알림은 저장하지 않은 `Message` 를 알림 채널 어댑터로 바로 보낸다(`Outbox` 를 쓰지 않는다 — 워커가 죽어도 나가야 한다). 멱등 키 `watchdog:<해시>:<구간>:<종류>:<수신자>`.
- 보내기가 실패하면 상태에 쓰지 않아 다음 주기에 다시 시도한다. 예상 못 한 예외는 종류 이름만 출력한다(내용·비밀 없음).
- 로그 수준: DB 연결 오류(`OperationalError`·`InterfaceError`)는 두 바퀴 연속 나야 error 다 — 첫 바퀴는 warning. 바퀴 단위로 세고(`problems` 는 상태 파일의 `conn_errors`, 명령 루프는 메모리) 연결 오류 없이 끝난 바퀴가 센 것을 지운다. 다른 예외는 첫 바퀴부터 error, `--once` 의 명령 쪽은 바로 error. 운영자 알림(`check_error:…`)은 그대로.
- 주기 루프는 바퀴를 시작하기 전에 `close_old_connections()` 로 쓸 수 없는 DB 연결을 치운다(요청 신호가 없어 스스로 해야 한다). 안 하면 DB 가 돌아와도 죽은 연결로 계속 실패한다. `--once` 는 새 프로세스라 필요 없다.
- `--once` 는 한 번 돌고 문제 수와 알림 수를 출력한다(`kit_watchdog: 문제 N건, 알림 M건`). 보내기 실패면 종료 1. `--dry-run` 은 보내지 않고 상태도 쓰지 않는다.

## 백업·복원 — `ops/backup.sh`·`ops/restore-check.sh`

- `backup.sh`: DB 덤프(`pg_dump -Fc`)와 파일 저장소 묶음을 `KIT_BACKUP_DIR` 에 쓰고 `status.json`(`{ok, step, finished_at, files}`)을 원자적으로 갱신한다. 실패하면 `ok: false` 와 실패 단계. **파기 원장·복구 키는 넣지 않는다.**
- `restore-check.sh`: 새 DB 에 복원해 확인한다. 순서 **keys → restore → reapply → reencrypt → boot** 는 고정이고, 앞 표식이 없으면 종료 코드 2 로 멈춘다.
  `restore` 는 파기 재적용 표식(`KIT_PURGE_REPLAY_MARKER`)을 걸어 `reapply`(`kit_privacy reapply-purges --ledger <폴더>`)가 끝날 때까지 `/readyz` 를 503 으로 둔다. `reencrypt` 는 `kit_privacy rotate`, `boot` 는 복원 DB 로 `kit_check --deploy`.

## 템플릿 — `ops/`

| 파일 | 내용 |
|---|---|
| `django/Dockerfile` | 고객 저장소 루트를 문맥으로. 키트는 `vendor/` 에서만(휠하우스가 있으면 인터넷 없이), 서버는 `ops` 의존성 그룹(gunicorn·psycopg), 비루트 |
| `django/compose.yml` | `db`·`migrate`(마이그레이션 뒤 `kit_check --deploy`)·`app`(healthcheck: 컨테이너 안 `/healthz`)·`worker`(healthcheck: 그 워커의 박동이 90초 안)·`watchdog`(워커가 healthy 가 된 뒤 뜬다)·`caddy`, `--profile minio` |
| `django/compose.e2e.yml` | MailHog 겹침 파일(시험 전용) |
| `django/compose.public.yml` | 공개 데모 겹침 파일(K33) — `DEMO_PUBLIC=1`·앱 프로세스 하나·`kit_check --demo`·`watchdog` 만 백업 점검 끔(`KIT_BACKUP_STATUS_FILE` 비움) |
| `django/.env.example` | 환경 변수 목록(값 비움) |
| `backup.sh`·`restore-check.sh`·`e2e.sh` | 위 절 |
| `systemd/` | 백업 타이머, 컨테이너 감시를 쓰지 않는 호스트용 감시 타이머 |
| `HANDOVER.md` | 인수인계 순서 |

Python·PostgreSQL·Caddy·MailHog 이미지는 digest 로 고정한다. `KIT_PYTHON_IMAGE`·`KIT_POSTGRES_IMAGE`·`KIT_CADDY_IMAGE`·`KIT_MAILHOG_IMAGE` 로 받는 곳을 바꾼다(PR 검사는 미러에서 받는다).

종단 시험(`ops/e2e.sh`): 빈 VM → 올리기 → `kit_check --deploy` → `demo_seed` → 백업 → 복원 점검 → 워커 정지 후 10분 안에 운영자 메일 1통(MailHog), 30분 동안 추가 0통 → 감시 정지에도 `/readyz` 불변.
PR 검사(작업마다 10분 안)는 `E2E_FAST=1` 로 같은 길을 줄여 돈다: 워커를 세운 뒤 박동 기록(`WorkerHeartbeat`)을 10분 전으로 돌려 90초 임계를 기다리지 않고 감시가 알리게 하고(알림 1통 확인), 「추가 0통」은 시간이 아니라 감시 바퀴 수(`E2E_QUIET_CYCLES`, 기본 5바퀴 — `KIT_WATCHDOG_INTERVAL=3`)로 센다. 실시간 90초·30분 판정은 `E2E_FAST` 없이 돌린 전체 길이다.
