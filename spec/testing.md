# 시험 규약

저장소의 시험(PR 검사)이 지키는 시간·격리·계측 규약. 모든 작업의 한도는 10분(`timeout-minutes: 10`)이고, 잡 한도는 멈춘 작업만 끊는 안전선이다 — 잡 시간으로 시험을 판정하거나 조이지 않는다(`tools/check_timeouts.py`).

## 시간 한도

| 한도 | 값 |
|---|---|
| 시험 본문 CPU | 1.0초(`TEST_CPU_LIMIT`, CI 1.5, 0 이면 끔) — `django/conftest.py` |
| 시험 하나의 벽시계 | 10초(`pytest-timeout`) |
| PR 검사 작업 | 10분(대표 결정 12-05). 멈춘 작업만 끊는 안전선 |

한도·시험 수·건너뜀 수는 줄임을 이유로 바꾸지 않는다. 시험을 옮기거나 건너뛰거나 칸(조합)을 줄이지 않는다.

## 계측

- junit(`--junitxml`)에는 시험마다 `cpu_seconds`(본문 CPU)·`setup_seconds`·`call_seconds` 가 남는다(teardown 은 벽시계 `time` 에서 뺀 나머지). `tools/junit_report.py` 가 단계 합(setup·call·teardown), 모듈별 상위, 정규화 지표(시험 벽시계 합 ÷ 본문 CPU 합; `--step-seconds` 로 pytest 단계 시간을 주면 그것도)를 낸다. PR 요약이 칸마다 싣는다.
- `tools/pytest_probe.py`(로컬·수동, CI 기본 경로에 넣지 않는다): 연결 계측(질의 종류·단계·모양별 건수·시간), fixture 별 자기 몫과 질의 수, 함수 범위 `autouse` fixture 의 시험당 고정 비용, 시험 앞 시간. `PYTHONPATH=../tools pytest -p pytest_probe` 로 켜면 터미널 요약과 `probe.json` 이 나온다.
- 데모 웹 칸은 Playwright JSON 보고서(`playwright-report.json`)를 `tools/playwright_report.py` 로 프로젝트·spec 별 합으로 요약해 PR 요약에 싣는다.
- 납품 묶음 칸은 묶음 만들기 명령별 시간(`KIT_VENDOR_TIMING_LOG`)과 컨테이너 두 개의 단계 시각(`demo-check.sh` 의 `[단계]` 줄, `KIT_VENDOR_LOG`)을 PR 요약에 싣는다.
- 시험 마감(`KIT_TEST_DEADLINE` = 작업 시작 + `KIT_DEADLINE_SECS`(워크플로 env 한 곳, 한도 − 20초 = 580)초)을 넘으면 `conftest.py` 가 남은 시험을 멈추고 junit·느린 시험 목록을 남긴다 — 멈춘 시험만 끊는 장치이고, 끝난 시각으로 시험을 판정하는 경고·실패는 두지 않는다.
- 한 칸의 시간은 한 run 으로 판정하지 않는다. 같은 tip 의 전체 행렬을 세 번(자동 1 + 재실행 2) 돌려 칸별 최악 값을 쓴다.

## 시험 앞 시간

- DB 칸의 apt 설치(HarfBuzz 부분집합, 문서 렌더러 전용)는 시험 시작 앞에서 기다리지 않는다. conftest 의 문(`_await_documents_runtime`)이 문서 렌더러 자식을 처음 띄우는 자리(`render._env()`, 자식을 띄우는 세 곳 모두)에서 상태 파일(`KIT_TEST_APT_STATUS`, CI 는 `$RUNNER_TEMP/apt.status`)을 기다린다 — 그 사이 다른 시험이 먼저 돈다. 설치가 실패했거나 120초 안에 끝나지 않으면 그 자리의 시험이 실패한다(조용히 느린 글꼴 길로 넘어가지 않는다).
- 미리 띄운 렌더러(forkserver)는 문서를 쓰는 시험 모듈의 첫 시험 앞(본문 CPU 한도 밖)에서 띄운다 — 문을 지나므로 apt 가 끝난 뒤에 뜨고, 문서 시험이 아닌 시험은 그동안 먼저 돈다.

- DB 와 무관한 긴 준비(서브프로세스 몇 개)는 시험 모듈이 `kit_prestart()` 를 두면 conftest 가 수집이 끝난 직후 불러, 시험 DB 를 만들거나 다른 시험이 도는 동안 먼저 돌린다(`test_core_ext_registry_entrances`). 자식의 회수(wait)는 그 모듈의 픽스처까지 미룬다 — 시험 본문 중에 회수하면 자식이 쓴 CPU 가 그 시험의 CPU 한도에 얹힌다. 시험 본문·판정은 그대로고 벽시계만 준다.
- CI 의 DB 칸은 템플릿 덤프가 없으면 `python -m tests.db_template build` 가 pytest 보다 먼저 시험 DB 를 만든다(`KIT_TEST_DB_BUILD`, `tools/pgtpl.sh`·`mytpl.sh`). pytest 는 그 끝(`KIT_TEST_DB_TEMPLATE_STATUS`)을 수집 뒤 시험 밖에서 최대 60초 기다린다.
- `run_checks()` 를 부르는 점검 시험은 Django 내장 모델 점검(`check_all_models`)을 같은 모델 집합이면 한 번만 돌린다(conftest `_cached_django_model_check`). 키트 점검(`kit_` id)은 매번 돈다.
- 같은 데모 시드를 시험마다 다시 만들지 않는다 — 시나리오 시험은 `shared_fixture` 로 모듈에서 한 번 만들고(시험은 세이브포인트 안에서 돈다), 채널·결제 가짜처럼 DB 밖 상태는 `enter` 가 시험마다 시드 직후 모습으로 되돌린다.

## transactional 시험의 teardown

`transaction=True`·`live_server` 시험은 끝에 전 테이블 flush(+ post_migrate)를 돌던 것을 **그 시험이 쓴 표만 비운다**(PostgreSQL·MySQL). 코드는 설치되는 시험 도구 `sandcorp_kit.core.db_testing` 한 곳이고 키트와 앱이 같이 쓴다. 루트 `conftest.py` 의 `pytest_plugins = ["sandcorp_kit.core.db_testing"]` 한 줄이 켠다(pytest·pytest-django 필요 — 키트의 런타임 의존성이 아니고, 이 모듈을 부르지 않으면 없어도 된다).

- 쓴 표는 시험 중 모든 연결의 `execute_wrapper` 가 INSERT·UPDATE·DELETE 문에서 모은다. 연결에 거는 함수는 하나이고 부를 때의 시험 추적으로 넘긴다 — 앞 시험에서 열린 채 남은 스레드의 연결(`live_server` 의 keep-alive + `CONN_MAX_AGE`)도 지금 시험이 센다.
- 비우기는 `DELETE FROM` 을 한 트랜잭션에서 한다(MySQL 은 외래 키 확인을 잠시 끈다). 시퀀스는 되돌리지 않는다(전체 flush 도 같다).
- 아직 커밋되지 않은 쓰기(끝나지 않은 요청)는 커밋을 기다렸다가 지운다. PostgreSQL 은 DELETE 앞에 `LOCK TABLE … IN EXCLUSIVE MODE` 로 비울 표를 잡고, MySQL 은 DELETE 가 기다린다. 기다리는 동안 더 쓴 표도 같이 비운다.
- 시작 때 이미 행이 있던 표(ContentType·권한·전역 역할·마이그레이션 자료)는 시험이 쓰면 전체 flush 로 돌아간다. 전체 flush 뒤에는 시작 상태를 다음 시험에서 다시 잰다.
- 해석 못 한 문장(COPY·TRUNCATE·WITH 문 등)·여러 DB·`reset_sequences`·`serialized_rollback`·`available_apps` 도 전체 flush 로 돌아간다. DDL 은 끝난 뒤 표·칸 모양이 시작과 다를 때, `django_migrations` 는 행 수가 다를 때 돌아간다.
- 비운 뒤 확인 질의 하나(표마다: 시작 때 빈 표는 행 없음, 행이 있던 표는 같은 행 수)가 어긋나면 — 추적이 놓친 쓰기 — 전체 flush 로 돌아간다.
- `KIT_TEST_FULL_FLUSH=1` 이면 이 방식을 끈다(비교·진단용). 요약 줄 「transactional teardown — 쓴 표만 N · 전체 flush M」 이 칸마다 남는다.
- 확인 도구 `assert_fast_teardown()`: 블록 안의 쓰기 뒤에 실제 teardown 의 비우기를 돌려, 빠른 길로 끝났고 모든 모델 표의 행 전체가 블록 앞과 같은지 단언한다. 아니면 표나 문장을 말한다. `transaction=True` 시험의 첫 쓰기 앞에서 연다.
- 새 방식과 전체 flush 의 뒤 상태(표별 행 수)·잠금 대기·남은 연결·확인 도구는 `django/tests/shared/test_fast_flush.py` 가 대조한다. 한 가지 다른 점: 전체 flush 는 post_migrate 가 다시 안 만드는 마이그레이션 자료(`kit_core_opssettings` 한 행)를 지운다 — 새 방식은 쓰지 않은 그 행을 그대로 둔다.

## 시험 폴더와 바뀐 모듈만 도는 PR 검사

- 키트 시험은 `django/tests/<모듈>/` 에 `src/sandcorp_kit/<모듈>/` 과 같은 모양으로 둔다. 여러 모듈에 걸친 시험(저장소 검사 `check_*`·CI·납품 묶음·마이그레이션 같은 설정·계측)은 `tests/shared/`. 시험 파일 이름은 폴더가 달라도 겹치지 않게 하지만, pytest 가 경로로 불러(`--import-mode=importlib`) 겹쳐도 깨지지 않는다.
- 폴더 바로 아래의 `settings.py`·`kit_testapp/`·`mcp_helpers.py`·`shared_rows.py` 같은 공용 도우미는 `tests/` 에 두고 `tests.<이름>` 으로 부른다(납품 묶음이 일부를 복사한다 — `kit_vendor.DEMO_TEST_HELPERS`). 모듈 폴더 이름과 같은 도우미 이름은 쓰지 않는다.
- 개발 중에는 바꾼 모듈 폴더만(`uv run pytest tests/<모듈>`). PR 검사도 모듈 폴더(`src`·`tests`)만 바뀐 PR 이면 `tools/ci_gate.py` 가 그 모듈 + 그것을 쓰는 모듈 + `tests/shared` 만 pytest 에 넘긴다. 모듈 사이 의존은 `src/sandcorp_kit` 의 import(와 `sandcorp_kit.…` 점 경로 문자열)에서 읽어 만든다. 코어(바닥 층)·마이그레이션·`tests/shared`·`kit_testapp`·conftest·설정·워크플로·spec 등이 걸리거나 걸린 모듈이 절반을 넘으면 전체, main push·수동 실행도 전체. 데모 시나리오(`example/tests`)는 모듈만 바뀐 PR 에서는 돌지 않는다.

## 시험당 고정 비용·실시간 기다림

- 모든 시험이 치르는 `autouse` fixture 는 시험당 0.1ms 안쪽이어야 한다(`pytest_probe` 의 「시험당 상시 고정 비용」으로 잰다). 건마다 새로 열던 별도 연결(보안 기록 지우기)은 세션 동안 열어 둔다. 빠른 해시 설정은 시험마다 겹을 거는 그대로 둔다 — 그 겹이 시험이 `settings` 를 직접 대입한 것을 시험 끝에 걷어 주는 격리 그물이기도 하다.
- 만료·기다림을 시험하는 계약 시험은 고정 `sleep` 을 두지 않는다. 프로세스 안 백엔드(상태 캐시 `db`·`memory`, 잠금 `memory`)는 가짜 시계(`tests/state_backends.py` `ManualClock`·`manual_clock`·`pass_time`)로 시간을 돌려 기다리지 않고, 서버 시계를 쓰는 백엔드(Redis, `db` 잠금의 타이머)는 실제 시간을 사건(값이 사라짐·잡힘)으로 기다린다. 「기다리는 쪽이 아직 못 끝냈다」를 보일 때는 서버의 잠금 대기(`wait_blocked`)를 사건으로 삼는다.

## 모듈 범위 공유 준비와 격리

같은 테넌트·사용자·멤버십·시드를 시험마다 다시 만들던 `world` 류 fixture 를 모듈에서 한 번만 만든다(`django/tests/shared_rows.py`, `shared_fixture(build, enter, name=…)`).

- 모듈의 첫 시험이 `db` fixture 를 돌리기 바로 앞에서 바깥 `atomic()` 을 열고 `build()` 가 행을 만든다. 시험마다의 `db` 는 그 안에서 세이브포인트로 돈다(Django `TestCase.setUpClass` 와 같은 꼴). 모듈이 끝나면(또는 아래에서 닫으면) 롤백한다.
- **DB 행만 공유한다.** 시계(`FixedClock`)·`with_tenant` 같은 컨텍스트 변수는 `enter` 가 시험마다 다시 건다. 시험에는 공유 값의 깊은 복사를 준다.
- 공유하지 않는 시험: transactional 시험, 공유 fixture 를 안 쓰는 시험(그 앞에서 공유를 닫는다 — 안 그러면 공유 행이 보인다), 별도 연결·스레드로 쓰는 시험. 이때 `shared_fixture` 는 시험 몫으로 새로 만든다(예전 함수 범위 fixture 와 같다).
- **지문 검사**: 공유 준비가 쓴 표마다 행 전체의 해시를 만들어 두고 시험마다 끝난 뒤 같은지 본다. 다르면 그 시험을 실패(teardown error)시키고 공유를 닫는다(다음 시험이 다시 만든다). 보안 기록 표(`kit_audit_event`·`kit_audit_chain_head`)는 별도 연결로 커밋돼 늘 수 있으므로 만들 때의 행이 그대로 있는지만 본다.
- **무작위 순서**: PostgreSQL 16 칸이 `pytest-random-order`(개발 의존성, MIT — 런타임·extras 에 넣지 않는다)로 상시 무작위 순서로 돈다. 시드는 로그 머리에 나오고 `--random-order-seed=<값>` 으로 재현한다. 섞는 것은 Django 와 같은 묶음(롤백 시험 → transactional 시험 → DB 안 쓰는 시험) 안에서만이다 — transactional 시험의 flush 가 마이그레이션 자료를 지운다.
- transactional 시험은 `kit_core_opssettings` 전역 행의 유무를 가정하지 않는다 — 전체 flush 가 이 마이그레이션 행을 지우고, 무작위 순서에서는 앞서 도는 시험에 따라 있기도 없기도 하다(필요한 시험은 스스로 `get_or_create(scope_key="*")` 한다).
- 시험이 `settings` 를 직접 대입하면 그것을 시험 끝에 걷는 것은 시험마다 거는 `_fast_password_hasher` 의 `override_settings` 겹이다 — 세션 fixture 로 올리지 않는다.
- `world` 류 fixture 를 틀 위로 옮긴 모듈은 `django/tests` 와 `example/tests` 에 걸친다(`example/tests` 는 납품 묶음에도 들어가므로 `tests/shared_rows.py` 도 `kit_vendor.DEMO_TEST_HELPERS` 로 함께 간다). 로그인한 `Client`·가짜 시계·가짜 채널·`override` 같은 메모리 객체는 모듈에서 만들지 않고 `enter` 가 시험마다 만든다. 별도 연결·스레드를 쓰는 시험(`transaction=True`)은 `shared_fixture` 의 새로 만들기 길을 탄다.

## 데모 웹 칸의 고정 단계

- `node_modules` 캐시(키에 `ui/` 내용 해시)가 적중하면 `ui` 설치·빌드와 `npm ci` 를 건너뛴다 — 복사된 `@sandcorp-kit/ui`(빌드 결과 포함)가 그 캐시에 있다.
- Next 빌드 캐시(`.next/cache`)는 웹 도구 캐시 한 항목(pnpm 저장소·브라우저·글꼴)에 든다 — 따로 복원·저장하는 단계 둘이 없다.
- Next 서버 다섯(타입마다 하나, 포트 3101~)을 빌드 직후 린트·타입 기다림과 겹쳐 띄우고, Playwright 는 `KIT_E2E_NEXT_UP=1` 일 때 떠 있는 서버를 받는다(`reuseExistingServer`). 시험·타입 다섯·`workers: 1` 은 그대로다.

## 공용 검증기를 조일 때

공용 검증기(연락처·이메일·전화 같은 입력 검사)를 조이면, 채택 앱이 이미 가진 입력 표본(가짜 값)을 먼저 통과시키는 시험을 둔다. 0.9.0 이 연락처 검증을 조여 앱의 기존 자유 글 연락처를 거절했고 0.9.1 에서 고쳤다 — 표본은 `django/tests/inquiry/test_inquiry_contact.py` 의 `_LEGACY_FREE_TEXT`.
