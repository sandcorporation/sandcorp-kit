# 공개 데모 배포

예제 앱(`django/example/`)을 공개 데모 겹침(`ops/django/compose.public.yml`)으로 운영 서버(arm64)에 올린다. 앱(Django)과 화면(Next)이 이미지 둘이고, 서버에서는 빌드하지 않고 미리 구운 이미지를 받는다. 바깥 포트는 화면 하나다.

```text
main push ─┬─ PR 검사(pr-check.yml)  ─┐
           └─ 데모 이미지(arm64)     ─┴─ production 브랜치 fast-forward ─ production push → Jenkins(`Jenkinsfile`) → deploy-demo.sh
```

| 항목 | 값 |
|---|---|
| 워크플로 | `.github/workflows/demo.yml` — 잡 `check`(PR 검사 호출)·`image-arm64 (app)`·`image-arm64 (web)`·`promote`·`latest`. 직접 실행(`workflow_dispatch`)도 main 에서 돌린 것만 승격 |
| 이미지 | 앱 `ghcr.io/<소유자>/sandcorp-kit-demo`(Dockerfile `ops/django/Dockerfile`: 예제 앱 + 그 커밋의 키트 소스, 납품 묶음 `demo`), 화면 `ghcr.io/<소유자>/sandcorp-kit-demo-web`(`ops/django/Dockerfile.web`: 예제 프런트 `django/example/web` 을 빌드한 Next). 둘 다 linux/arm64만 — 받아쓰는 서버가 arm64. 저장소를 따로 둔 까닭: 배포 라이브러리가 이미지마다 「저장소 + 커밋 sha 태그」로 확인한다 |
| 빌드 | `image-arm64` 잡이 앱·화면을 행렬 둘로 나눠 네이티브 러너 `ubuntu-24.04-arm` 에서 굽는다(에뮬레이션 없음, 잡 한도 10분 안에 들게 나눈 값). 레지스트리 캐시 태그는 이미지 저장소마다 `buildcache-arm64`. 납품 묶음의 휠·npm 캐시는 묶음을 만드는 기계(arm64 러너)의 것이라 의존성 캐시 키도 `vendor-deps-arm64-…` 로 따로 둔다 |
| 태그 | 두 이미지 모두 `<커밋 sha 40자>` — 검사 전에 올라간다. `latest` — production 이 그 커밋까지 승격된 뒤에만 둘 다 옮긴다. 배포는 sha 태그로 한다 |
| production | 검사·이미지 둘이 모두 초록일 때만 그 커밋으로 fast-forward(`tools/promote.sh`). 강제 push 는 없고, 갈라지면 실패. 되돌리기는 main 에 되돌림 PR |
| compose | `ops/django/compose.yml` + `compose.public.yml` + `compose.demo.yml`(이미지 pull·빌드 없음·caddy 제외) |
| 포트 | 화면(`web`) 하나 `${KIT_DEMO_BIND:-127.0.0.1}:${KIT_DEMO_PORT:-18700}` → 컨테이너 3000. 앱은 포트를 열지 않는다 — 화면이 `/kit/*`·`/api/*` 를 compose 망의 `app:8000` 으로 넘긴다(Next rewrites, 넘길 곳은 이미지를 구울 때 정해진다). 기본은 서버 안(루프백)에서만 열려 호스트 네트워크의 앞단 프록시가 닿는다 — 브리지 주소가 필요할 때만 `KIT_DEMO_BIND` 를 바꾼다. `0.0.0.0`(모든 인터페이스)은 쓰지 않으며 스크립트가 거부한다. TLS·도메인은 서버 앞단 프록시(가리키는 곳은 그대로 이 포트) |
| 라우팅 | 같은 출처 하나라 세션·CSRF 쿠키가 그대로 선다. rewrites 를 고른 까닭: 컨테이너가 하나 덜 들고(작은 프록시를 따로 두지 않는다), 로컬·PR 검사의 `next start` 와 같은 경로다. 앱은 화면이 보낸 `Host: app:8000` 을 받으므로 공개 모드에서 `ALLOWED_HOSTS` 에 `app` 을 더한다. CSRF 신뢰 출처는 `DEMO_WEB_ORIGINS`(쉼표), 비어 있고 `DJANGO_BEHIND_PROXY=1` 이면 `DJANGO_ALLOWED_HOSTS` 의 이름마다 `https://<이름>` 을 쓴다. 방문자 IP 는 앞단 프록시의 `X-Forwarded-For` 를 화면이 이어 붙여 앱에 넘기므로, 배포 스크립트가 compose 망 대역을 `KIT_TRUSTED_PROXIES` 에 자동으로 더한다(`.env` 의 값은 그대로) |
| 서비스 | `db`·`migrate`(한 번 돌고 끝)·`app`(프로세스 하나)·`web`·`worker`·`watchdog`. minio·caddy 는 올리지 않는다 |
| 시드 날짜 | 공개 모드의 시드는 오늘(데모 시간대 KST) 기준 상대 날짜다 — 예약은 오늘 앞뒤, 확정 대기는 4일 전에 접수, AI 요약 문장은 시드한 확정 대기 건수를 그대로 쓴다. 그래서 대시보드 숫자와 요약이 같은 날·같은 자료를 본다. 고정 시각 모드(`DEMO_NOW`)와 시험은 옛 고정 날짜를 쓴다. 00:00~04:00 KST 에는 화면의 「오늘」이 다음 날로 넘어가 초기화(04:00)가 시드를 다시 넣을 때까지 오늘 칸이 비어 보일 수 있다 |
| 초기화 | 매일 04:00 KST — `worker` 의 `demo.public.reset` 이 시드·방문자 테넌트의 데이터를 지우고 오늘 기준으로 시드를 다시 넣는다 |
| 시드 판 | 시드 코드(`demo_seed.py`)의 해시가 DB 에 적힌 판과 다르면 배포 스크립트가 교체 뒤 초기화를 한 번 돌린다(`demo_reset --if-stale`). 같으면 아무것도 지우지 않는다. 실패하면 종료 코드 2(이미지는 교체된 채) |
| 첫 화면 | 화면(Next)의 `/` → 로그인 전이면 `/login` — 체험 계정(원장·관리자·강사·열람자) 버튼. 버튼 글(`원장으로 체험`·`관리자로 체험`)은 앱의 `/public/status` 가 받침에 맞는 조사로 만들어 준다(`public/josa.py`). 누르면 로그인하고 `/`(대시보드)로 넘어간다 |
| 로그인 뒤 화면 | 메뉴 `/`(대시보드: 기준일·AI 요약·월 예약·확정 대기·취소·수강생·날짜별 예약·할 일)·`/bookings`(예약)·`/students`(수강생 목록·상세)·`/automation`(AI 자동화)·`/shop`(상품)·`/cart`(장바구니)·`/orders`(내 주문) — 상품·주문은 주문 권한이 있는 역할에만 보인다. AI 검색의 문장(이번 주·오늘·취소·확정 대기 등)은 데모용 가짜 AI 가 목록 조건으로 바꾼다. 공개 모드(`DEMO_PUBLIC`)가 아니면 체험 버튼은 없다 |
| 감시 | `watchdog` 은 `worker` 가 건강해진 뒤에 뜬다. 백업 점검은 끈다 — 데모는 매일 지우는 가짜 데이터라 백업이 없다(`compose.public.yml` 이 watchdog 에만 `KIT_BACKUP_STATUS_FILE` 을 비운다. `migrate` 의 `kit_check --deploy` 는 그대로 백업 설정을 요구한다) |

배포는 `Jenkinsfile`(공용 라이브러리 `sandcorpDeploy`, 이름 `Kit Demo`)이 production push 로 돈다. 이미지 확인은 라이브러리가 하고(`Jenkinsfile` 의 이미지 둘 — `APP_IMAGE`·`WEB_IMAGE` = 올릴 이미지:커밋 sha), 올리는 순서는 `ops/django/deploy-demo.sh` 에 있다. 손으로 돌릴 때도 같다:

```sh
APP_IMAGE=ghcr.io/<소유자>/sandcorp-kit-demo:<커밋 sha> WEB_IMAGE=ghcr.io/<소유자>/sandcorp-kit-demo-web:<커밋 sha> KIT_DEMO_DIR=<.env 가 있는 폴더> ops/django/deploy-demo.sh   # 이미지 참조는 인자(앱, 화면 순)로도 줄 수 있다
```

받기(앱·화면) → 데이터베이스 → `migrate`(시드·`kit_check --deploy`·`kit_check --demo`) → `app`·`worker`·`watchdog` 교체 → `web` 교체 → 컨테이너 헬스 확인. 앱이 프로세스 하나(가짜 저장소가 프로세스 메모리)라 겹쳐 띄울 수 없어 교체 중 몇 초는 응답이 없다. 교체 뒤 헬스가 실패하면 앞에 떠 있던 앱·화면 이미지 둘로 되돌린다(앞 이미지가 하나라도 없으면 되돌리지 않는다. 화면이 없던 옛 판에서 이 판으로 올린 첫 배포가 그렇다)(`autoRollback` 은 쓰지 않는다 — 되돌림은 스크립트가 한다). 마이그레이션은 되돌리지 않는다.

**설정 위치.** compose 파일은 Jenkins 체크아웃(워크스페이스)의 것이고, 비밀값 `.env` 는 Jenkins 전역 변수 `KIT_DEMO_DIR` 폴더의 `.env` 다(기본값 없음). Jenkins 의 `DEPLOY_DIR` 은 다른 앱이 쓰는 전역 변수라 읽지 않는다. 전역 변수는 모든 `sh` 단계에 그대로 보이므로 스크립트가 `KIT_DEMO_DIR` 을 직접 읽는다(`Jenkinsfile` 은 `KIT_DEMO_DIR`·`DEPLOY_AGENT` 가 비면 멈추고, 스크립트는 `KIT_DEMO_DIR` 이 비면 교체 전 1 로 멈춘다). 스크립트가 그 파일을 `docker compose --env-file` 로 넘기고 서비스의 `env_file` 도 같은 파일을 가리키게 한다(`KIT_ENV_FILE`, `compose.demo.yml`). `.env` 가 없으면 아무것도 바꾸기 전에 종료 코드 1 로 멈춘다. Jenkins 전역 변수 `DEPLOY_AGENT`(배포 에이전트 라벨)·`KIT_DEMO_DIR` 의 값은 파일에 적지 않는다.

| 종료 코드 | 뜻 |
|---|---|
| 0 | 교체 완료 |
| 1 | 교체 전에 실패(`.env`·이미지 참조·받기·데이터베이스·마이그레이션). 떠 있던 서비스는 그대로 |
| 2 | 교체 중·뒤에 실패. 앞 이미지로 되돌렸든 되돌리지 못했든 같다 — 출력의 마지막 줄이 어느 쪽인지 말한다 |

**헬스는 컨테이너 기준이다.** Jenkins 실행기는 호스트가 아니라 도커 컨테이너(호스트 도커 소켓 사용) 안에서 돌 수 있어 그 안의 `127.0.0.1` 은 호스트가 아니다 — 호스트 포트로 붙는 확인은 하지 않는다(첫 배포가 그래서 종료 2 로 멈췄다). 교체(`docker compose up --wait`)가 컨테이너의 `healthcheck` 를 기다리고(`unhealthy` 면 바로 실패), 끝나면 `docker inspect` 로 `app`·`worker`·`web` 이 `healthy` 인지 한 번 더 본다. 되돌림도 같은 교체 함수를 쓴다. `app` 의 healthcheck 는 컨테이너 안에서 `/healthz` 를 부르고, `worker` 의 healthcheck 는 그 워커가 90초 안의 박동을 썼는지 본다(둘 다 `ops/django/compose.yml`). `web` 의 healthcheck 는 컨테이너 안에서 `/login` 을 부른다(`compose.demo.yml`).

**운영에서 초기화·박동 확인**(서버에서, 컨테이너 이름은 `<KIT_PROJECT>-<서비스>-1`, 기본 `kit-demo-worker-1`):

```sh
docker inspect -f '{{.State.Health.Status}}' kit-demo-worker-1                      # healthy 면 박동이 90초 안에 있다
docker exec kit-demo-worker-1 python manage.py kit_jobs history demo.public.reset --limit 3   # 지난 회차(ok·시각)
docker exec kit-demo-worker-1 python manage.py kit_jobs run demo.public.reset       # 초기화를 지금 한 번 돌린다(방문자·시드 데이터를 실제로 지운다)
```

`kit_jobs history` 의 마지막 회차가 어제 04:00 KST(19:00 UTC)이고 `ok` 면 매일 초기화가 돌고 있다. `watchdog` 로그의 `worker_stale` 한 줄이 배포 직후에만 나오고 곧 사라졌다면 위 순서(감시가 박동보다 먼저 뜬 것) 때문이었다.

실패 출력은 공개 PR 댓글에 실릴 수 있어 경로·주소·환경 값과 앱 로그를 찍지 않는다. 자세한 것은 서버에서 `docker compose logs` 로 본다.
PR 검사(`pr-check.yml` 의 잡 `demo`, 이름 「공개 데모 (이미지·e2e-public)」)가 납품 묶음에서 두 이미지를 짓고 이 스크립트로 compose 에 올린 뒤 바깥 포트 하나에 대해 `web/e2e-public` 을 돈다.

환경 변수(모두 선택, `.env` 에 있어도 된다): `KIT_PROJECT`(compose 프로젝트 이름, 기본 `kit-demo`)·`KIT_DEMO_BIND`(기본 `127.0.0.1`)·`KIT_DEMO_PORT`·`KIT_DEMO_WAIT`(컨테이너가 healthy 가 되기를 기다리는 초, 기본 90).

`.env` 키(`ops/django/.env.example` 을 복사해 `KIT_DEMO_DIR` 폴더에 둔다. 값은 서버에서 만든다):

| 키 | |
|---|---|
| `DJANGO_SECRET_KEY` · `DB_PASSWORD` | 필수. 서버에서 만든 무작위 값 |
| `DB_NAME` · `DB_USER` | 필수(`.env.example` 은 `kit`) |
| `DJANGO_ALLOWED_HOSTS` | 필수. 앞단 프록시가 넘기는 호스트 이름(화면이 앱으로 넘길 때 쓰는 `app` 은 공개 모드가 스스로 더한다) |
| `DJANGO_BEHIND_PROXY` | 필수, `1` — TLS 를 프록시가 끝낸다 |
| `KIT_ALLOW_FAKE` | 필수, `1` — 외부 효과는 fake 만 |
| `KIT_TRUSTED_PROXIES` | 필수. 앞단 프록시가 화면 컨테이너에 보이는 주소(쉼표) — 이 주소가 보낸 `X-Forwarded-For` 만 방문자 IP 로 본다. compose 망 대역은 스크립트가 더한다 |
| `DEMO_WEB_ORIGINS` | 선택. CSRF 신뢰 출처(쉼표, `https://<호스트>`). 비우면 `DJANGO_ALLOWED_HOSTS` 에서 만든다 |
| `KIT_TENANCY` | 선택(기본 `multi`) |
| `DJANGO_HSTS_SECONDS` | 선택 |
| `DEMO_PASSWORD` | 선택. 공용 체험 계정 비밀번호(기본은 공개 값) |
| `KIT_DEMO_BIND` · `KIT_DEMO_PORT` | 선택(기본 `127.0.0.1` · 18700). 바인드 주소는 주소 하나만 — `0.0.0.0` 은 쓰지 않는다 |
| `KIT_BACKUP_DIR` | 선택. 백업 폴더 마운트(데모는 백업이 없어 감시가 읽지 않는다) |

실제 키(`KIT_ENCRYPTION_KEYS`·`KIT_BLIND_INDEX_KEY`)와 저장소 폴더는 공개 겹침이 비운다. 실 키·실 번호가 있으면 `kit_check --demo` 가 올리기를 막는다.
