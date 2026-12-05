# 공개 데모 배포

예제 앱(`django/example/`)을 공개 데모 겹침(`ops/django/compose.public.yml`)으로 운영 서버(arm64)에 올린다. 서버에서는 빌드하지 않고 미리 구운 이미지를 받는다.

```text
main push ─┬─ PR 검사(pr-check.yml)  ─┐
           └─ 데모 이미지(arm64)     ─┴─ production 브랜치 fast-forward ─ production push → Jenkins(`Jenkinsfile`) → deploy-demo.sh
```

| 항목 | 값 |
|---|---|
| 워크플로 | `.github/workflows/demo.yml` — 잡 `check`(PR 검사 호출)·`image-arm64`·`promote`·`latest`. 직접 실행(`workflow_dispatch`)도 main 에서 돌린 것만 승격 |
| 이미지 | `ghcr.io/<소유자>/sandcorp-kit-demo` (linux/arm64만 — 받아쓰는 서버가 arm64). 예제 앱 + 그 커밋의 키트 소스(납품 묶음 `demo`) |
| 빌드 | `image-arm64` 잡이 네이티브 러너 `ubuntu-24.04-arm` 에서 굽는다(에뮬레이션 없음). 레지스트리 캐시 태그 `buildcache-arm64`. 납품 묶음의 휠·npm 캐시는 묶음을 만드는 기계(arm64 러너)의 것이라 의존성 캐시 키도 `vendor-deps-arm64-…` 로 따로 둔다 |
| 태그 | `<커밋 sha 40자>` — 검사 전에 올라간다. `latest` — production 이 그 커밋까지 승격된 뒤에만 옮긴다. 배포는 sha 태그로 한다 |
| production | 검사·이미지가 모두 초록일 때만 그 커밋으로 fast-forward(`tools/promote.sh`). 강제 push 는 없고, 갈라지면 실패. 되돌리기는 main 에 되돌림 PR |
| compose | `ops/django/compose.yml` + `compose.public.yml` + `compose.demo.yml`(이미지 pull·빌드 없음·caddy 제외) |
| 포트 | 앱 `${KIT_DEMO_BIND:-127.0.0.1}:${KIT_DEMO_PORT:-18700}` → 컨테이너 8000. 기본은 서버 안(루프백)에서만 열려 호스트 네트워크의 앞단 프록시가 닿는다 — 브리지 주소가 필요할 때만 `KIT_DEMO_BIND` 를 바꾼다. `0.0.0.0`(모든 인터페이스)은 쓰지 않으며 스크립트가 거부한다. TLS·도메인은 서버 앞단 프록시 |
| 서비스 | `db`·`migrate`(한 번 돌고 끝)·`app`(프로세스 하나)·`worker`·`watchdog`. minio·caddy 는 올리지 않는다 |
| 초기화 | 매일 04:00 KST — `worker` 의 `demo.public.reset` 이 시드·방문자 테넌트의 데이터를 지우고 시드를 다시 넣는다 |
| 첫 화면 | `/` — 체험 계정(원장·관리자·강사·열람자)으로 들어가는 버튼. 누르면 로그인하고 `/dashboard`(오늘 현황)로 넘어간다. 이미지에는 Next 프런트(`django/example/web`)가 없어 서버 렌더링 화면 하나만 둔다. 공개 모드(`DEMO_PUBLIC`)가 아니면 없는 주소(404) |
| 감시 | `watchdog` 은 `worker` 가 건강해진 뒤에 뜬다. 백업 점검은 끈다 — 데모는 매일 지우는 가짜 데이터라 백업이 없다(`compose.public.yml` 이 watchdog 에만 `KIT_BACKUP_STATUS_FILE` 을 비운다. `migrate` 의 `kit_check --deploy` 는 그대로 백업 설정을 요구한다) |

배포는 `Jenkinsfile`(공용 라이브러리 `sandcorpDeploy`, 이름 `Kit Demo`)이 production push 로 돈다. 이미지 확인은 라이브러리가 하고(`APP_IMAGE` = 올릴 이미지:커밋 sha), 올리는 순서는 `ops/django/deploy-demo.sh` 에 있다. 손으로 돌릴 때도 같다:

```sh
APP_IMAGE=ghcr.io/<소유자>/sandcorp-kit-demo:<커밋 sha> KIT_DEMO_DIR=<.env 가 있는 폴더> ops/django/deploy-demo.sh   # 이미지 참조는 첫 인자로도 줄 수 있다
```

받기 → 데이터베이스 → `migrate`(시드·`kit_check --deploy`·`kit_check --demo`) → `app`·`worker`·`watchdog` 교체 → 컨테이너 헬스 확인. 앱이 프로세스 하나(가짜 저장소가 프로세스 메모리)라 겹쳐 띄울 수 없어 교체 중 몇 초는 응답이 없다. 교체 뒤 헬스가 실패하면 앞에 떠 있던 이미지로 되돌린다(`autoRollback` 은 쓰지 않는다 — 되돌림은 스크립트가 한다). 마이그레이션은 되돌리지 않는다.

**설정 위치.** compose 파일은 Jenkins 체크아웃(워크스페이스)의 것이고, 비밀값 `.env` 는 Jenkins 전역 변수 `KIT_DEMO_DIR` 폴더의 `.env` 다(기본값 없음). Jenkins 의 `DEPLOY_DIR` 은 다른 앱이 쓰는 전역 변수라 읽지 않는다. 전역 변수는 모든 `sh` 단계에 그대로 보이므로 스크립트가 `KIT_DEMO_DIR` 을 직접 읽는다(`Jenkinsfile` 은 `KIT_DEMO_DIR`·`DEPLOY_AGENT` 가 비면 멈추고, 스크립트는 `KIT_DEMO_DIR` 이 비면 교체 전 1 로 멈춘다). 스크립트가 그 파일을 `docker compose --env-file` 로 넘기고 서비스의 `env_file` 도 같은 파일을 가리키게 한다(`KIT_ENV_FILE`, `compose.demo.yml`). `.env` 가 없으면 아무것도 바꾸기 전에 종료 코드 1 로 멈춘다. Jenkins 전역 변수 `DEPLOY_AGENT`(배포 에이전트 라벨)·`KIT_DEMO_DIR` 의 값은 파일에 적지 않는다.

| 종료 코드 | 뜻 |
|---|---|
| 0 | 교체 완료 |
| 1 | 교체 전에 실패(`.env`·이미지 참조·받기·데이터베이스·마이그레이션). 떠 있던 서비스는 그대로 |
| 2 | 교체 중·뒤에 실패. 앞 이미지로 되돌렸든 되돌리지 못했든 같다 — 출력의 마지막 줄이 어느 쪽인지 말한다 |

**헬스는 컨테이너 기준이다.** Jenkins 실행기는 호스트가 아니라 도커 컨테이너(호스트 도커 소켓 사용) 안에서 돌 수 있어 그 안의 `127.0.0.1` 은 호스트가 아니다 — 호스트 포트로 붙는 확인은 하지 않는다(첫 배포가 그래서 종료 2 로 멈췄다). 교체(`docker compose up --wait`)가 컨테이너의 `healthcheck` 를 기다리고(`unhealthy` 면 바로 실패), 끝나면 `docker inspect` 로 `app`·`worker` 가 `healthy` 인지 한 번 더 본다. 되돌림도 같은 교체 함수를 쓴다. `app` 의 healthcheck 는 컨테이너 안에서 `/healthz` 를 부르고, `worker` 의 healthcheck 는 그 워커가 90초 안의 박동을 썼는지 본다(둘 다 `ops/django/compose.yml`).

**운영에서 초기화·박동 확인**(서버에서, 컨테이너 이름은 `<KIT_PROJECT>-<서비스>-1`, 기본 `kit-demo-worker-1`):

```sh
docker inspect -f '{{.State.Health.Status}}' kit-demo-worker-1                      # healthy 면 박동이 90초 안에 있다
docker exec kit-demo-worker-1 python manage.py kit_jobs history demo.public.reset --limit 3   # 지난 회차(ok·시각)
docker exec kit-demo-worker-1 python manage.py kit_jobs run demo.public.reset       # 초기화를 지금 한 번 돌린다(방문자·시드 데이터를 실제로 지운다)
```

`kit_jobs history` 의 마지막 회차가 어제 04:00 KST(19:00 UTC)이고 `ok` 면 매일 초기화가 돌고 있다. `watchdog` 로그의 `worker_stale` 한 줄이 배포 직후에만 나오고 곧 사라졌다면 위 순서(감시가 박동보다 먼저 뜬 것) 때문이었다.

실패 출력은 공개 PR 댓글에 실릴 수 있어 경로·주소·환경 값과 앱 로그를 찍지 않는다. 자세한 것은 서버에서 `docker compose logs` 로 본다.
환경 변수(모두 선택, `.env` 에 있어도 된다): `KIT_PROJECT`(compose 프로젝트 이름, 기본 `kit-demo`)·`KIT_DEMO_BIND`(기본 `127.0.0.1`)·`KIT_DEMO_PORT`·`KIT_DEMO_WAIT`(컨테이너가 healthy 가 되기를 기다리는 초, 기본 90).

`.env` 키(`ops/django/.env.example` 을 복사해 `KIT_DEMO_DIR` 폴더에 둔다. 값은 서버에서 만든다):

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
| `KIT_DEMO_BIND` · `KIT_DEMO_PORT` | 선택(기본 `127.0.0.1` · 18700). 바인드 주소는 주소 하나만 — `0.0.0.0` 은 쓰지 않는다 |
| `KIT_BACKUP_DIR` | 선택. 백업 폴더 마운트(데모는 백업이 없어 감시가 읽지 않는다) |

실제 키(`KIT_ENCRYPTION_KEYS`·`KIT_BLIND_INDEX_KEY`)와 저장소 폴더는 공개 겹침이 비운다. 실 키·실 번호가 있으면 `kit_check --demo` 가 올리기를 막는다.
