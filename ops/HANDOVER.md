# 인수인계 — 운영 묶음

`ops/django/` 의 compose 묶음을 고객 서버에 올리고 넘기는 순서. 값은 모두 자리표시자다.

## 구성

| 서비스 | 하는 일 |
|---|---|
| `db` | PostgreSQL 16. 데이터는 `dbdata` 볼륨 |
| `migrate` | 한 번 돌고 끝: `migrate` 뒤 `kit_check --deploy`. 실패하면 아래 서비스가 뜨지 않는다 |
| `app` | gunicorn. `/healthz`(살아 있음)·`/readyz`(준비 상태) |
| `worker` | `kit_worker`. 외부 효과를 내보낸다 |
| `watchdog` | `kit_watchdog`. 워커와 다른 컨테이너에서 돌며 운영자에게 메일·문자를 보낸다. 멈춰도 `/readyz` 는 그대로 |
| `caddy` | TLS 종단 |
| `minio` | 선택: `--profile minio`. S3 호환 RustFS(Apache-2.0), API 9000 번·콘솔 없음. 앱은 `ENDPOINT_URL=http://minio:9000`, 자격은 `MINIO_ROOT_USER`·`MINIO_ROOT_PASSWORD`. 버킷은 처음 한 번 만든다(`create_bucket`) |

이미지는 digest 로 고정돼 있다. 판을 올릴 때는 `ops/django/compose*.yml`·`Dockerfile` 의 digest 를 함께 바꾼다(`docker buildx imagetools inspect <이미지:태그>`).

## 올리기

1. 저장소 루트에 `vendor/`(납품 묶음)·`pyproject.toml`·`uv.lock` 이 있어야 한다. 이미지는 `vendor/` 의 휠로만 깐다.
2. `cp ops/django/.env.example ops/django/.env` 뒤 값을 채운다.
   `KIT_ENCRYPTION_KEYS`·`KIT_BLIND_INDEX_KEY` 는 서버에서 만들고 **백업과 다른 곳**에 사본을 둔다.
3. `docker compose -f ops/django/compose.yml up -d --build --wait`
4. `docker compose -f ops/django/compose.yml exec app python manage.py kit_check --deploy` — 종료 코드 0 이어야 한다.
   `--health` 를 붙이면 어댑터 건강 검사까지 돈다.

## 점검 항목(`kit_check --deploy`)

시작 점검(필수 어댑터 바인딩·키·설정), 미확정 기록(결제 `unknown`·메시지 `unknown`) 계정, 그리고 배포 점검:
`DEBUG`, `SECRET_KEY`, 서명 키 길이, 암호화 키, TLS(쿠키·프록시 헤더·HSTS), 백업 설정과 파기 원장 위치.
경고는 종료 코드를 바꾸지 않는다.

## 백업·복원

- 매일: `ops/backup.sh`(systemd `kit-backup.timer` 가 부른다). 백업 폴더는 지나가기만 열리고(711) 덤프는 소유자만 읽는다. 결과는 `$KIT_BACKUP_DIR/status.json` 에 남고 감시가 읽는다.
  보관은 일 7·주 4·월 6(그날·그 주·그 달의 가장 늦은 백업, `KIT_BACKUP_KEEP_DAILY|WEEKLY|MONTHLY`). 정리는 새 백업이 성공한 뒤에만 한다.
- 복원 점검: `ops/restore-check.sh run <db 덤프> <storage 묶음> --ledger <파기 원장 폴더>`
  순서는 고정이다 — 키 → 복원 → 파기 재적용 → 재암호화 → 기동. 앞 단계를 건너뛰면 종료 코드 2.
  복원 직후부터 파기 재적용이 끝날 때까지 `/readyz` 는 503 이다.
- 파기 원장 폴더와 복구 키는 백업 경로 밖에 둔다. `kit_check` 가 겹치면 실패시킨다.
- 분기마다 한 번 복원 점검을 새 DB 에서 돌려 본다.

## 감시

워커 정지(90초 넘게 박동 없음), 디스크 여유, 백업 실패·오래됨, 죽은 Outbox, 실패한 작업, 미확정 결제·메시지, 어댑터 `down`(두 번 연속).
같은 문제는 한 번 알리고 `RENOTIFY`(기본 1시간)마다 다시 알린다. 해소되면 상태가 지워져 다시 생기면 새로 알린다.

## 종단 시험

`ops/e2e.sh` — 빈 VM 에서 올리기 → 점검 → 백업·복원 → 워커 정지 → 알림 1통(10분 안) → 30분 조용함 → 감시 정지에도 `/readyz` 불변.

## 공개 데모(`demo.example.com`, K33)

`docker compose -f ops/django/compose.yml -f ops/django/compose.public.yml up -d --build --wait`

- 마이그레이션 컨테이너가 `demo_seed` 뒤 `kit_check --demo` 까지 돈다. 실 키·실 번호·fake 아닌 어댑터가 있으면 올라가지 않는다.
- 로그인은 공용 체험 계정(`owner`·`director`·`teacher`·`viewer`)만이다. 가입·비밀번호 변경·소셜 로그인·클라이언트 등록은 닫혀 있다.
- 매일 04:00 KST 에 워커의 `demo.public.reset` 이 시드·방문자 테넌트의 데이터·세션·카운터를 지우고 시드를 다시 넣는다(이 서버의 다른 테넌트는 건드리지 않는다).
- 가짜 저장소 바이트는 프로세스 메모리다. 앱·워커가 각자 자기 메모리를 DB 의 살아 있는 파일 행과 대조해 주인 없는 바이트를 버린다(앱은 요청 중 60초마다, 워커는 10분마다 정리 작업에서). 총량 상한(`MAX_STORE_BYTES`, 기본 256MiB)을 넘으면 업로드·PDF 가 `demo_full`(503)로 거부된다. 재시작 크론은 필요 없다.
- 앱 프로세스는 하나다(가짜 저장소가 프로세스 안). 앞단 프록시 주소를 `KIT_TRUSTED_PROXIES` 에 넣어야 IP 한도가 방문자별로 걸린다.
- DNS·프록시·인증서·서버 자리는 이 저장소의 일이 아니다.
