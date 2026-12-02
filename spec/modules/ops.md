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

`--demo`(공개 데모 점검)는 K33.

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
- `--once` 는 한 번 돌고 문제 수와 알림 수를 출력한다(`kit_watchdog: 문제 N건, 알림 M건`). 보내기 실패면 종료 1. `--dry-run` 은 보내지 않고 상태도 쓰지 않는다.

## 백업·복원 — `ops/backup.sh`·`ops/restore-check.sh`

- `backup.sh`: DB 덤프(`pg_dump -Fc`)와 파일 저장소 묶음을 `KIT_BACKUP_DIR` 에 쓰고 `status.json`(`{ok, step, finished_at, files}`)을 원자적으로 갱신한다. 실패하면 `ok: false` 와 실패 단계. **파기 원장·복구 키는 넣지 않는다.**
- `restore-check.sh`: 새 DB 에 복원해 확인한다. 순서 **keys → restore → reapply → reencrypt → boot** 는 고정이고, 앞 표식이 없으면 종료 코드 2 로 멈춘다.
  `restore` 는 파기 재적용 표식(`KIT_PURGE_REPLAY_MARKER`)을 걸어 `reapply`(`kit_privacy reapply-purges --ledger <폴더>`)가 끝날 때까지 `/readyz` 를 503 으로 둔다. `reencrypt` 는 `kit_privacy rotate`, `boot` 는 복원 DB 로 `kit_check --deploy`.

## 템플릿 — `ops/`

| 파일 | 내용 |
|---|---|
| `django/Dockerfile` | 고객 저장소 루트를 문맥으로. 키트는 `vendor/` 에서만(휠하우스가 있으면 인터넷 없이), 서버는 `ops` 의존성 그룹(gunicorn·psycopg), 비루트 |
| `django/compose.yml` | `db`·`migrate`(마이그레이션 뒤 `kit_check --deploy`)·`app`·`worker`·`watchdog`·`caddy`, `--profile minio` |
| `django/compose.e2e.yml` | MailHog 겹침 파일(시험 전용) |
| `django/.env.example` | 환경 변수 목록(값 비움) |
| `backup.sh`·`restore-check.sh`·`e2e.sh` | 위 절 |
| `systemd/` | 백업 타이머, 컨테이너 감시를 쓰지 않는 호스트용 감시 타이머 |
| `HANDOVER.md` | 인수인계 순서 |

종단 시험(`ops/e2e.sh`): 빈 VM → 올리기 → `kit_check --deploy` → `demo_seed` → 백업 → 복원 점검 → 워커 정지 후 10분 안에 운영자 메일 1통(MailHog), 30분 동안 추가 0통 → 감시 정지에도 `/readyz` 불변.
