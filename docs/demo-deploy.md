# 공개 데모 배포

예제 앱(`django/example/`)을 공개 데모 겹침(`ops/django/compose.public.yml`)으로 운영 서버에 올린다. 서버에서는 빌드하지 않고 미리 구운 이미지를 받는다.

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
