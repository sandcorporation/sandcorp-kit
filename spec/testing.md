# 시험 규약

저장소의 시험(PR 검사)이 지키는 시간·격리·계측 규약. 시험 시간은 모든 작업이 3분 안(`timeout-minutes: 3`)이라는 한도에서 나온다(`tools/check_timeouts.py`).

## 시간 한도

| 한도 | 값 |
|---|---|
| 시험 본문 CPU | 1.0초(`TEST_CPU_LIMIT`, CI 1.5, 0 이면 끔) — `django/conftest.py` |
| 시험 하나의 벽시계 | 10초(`pytest-timeout`) |
| PR 검사 작업 | 3분 (예외 목록은 줄기만 한다, #192 에서 비운다) |

한도·시험 수·건너뜀 수는 줄임을 이유로 바꾸지 않는다. 시험을 옮기거나 건너뛰거나 칸(조합)을 줄이지 않는다.

## 계측

- junit(`--junitxml`)에는 시험마다 `cpu_seconds`(본문 CPU)·`setup_seconds`·`call_seconds` 가 남는다(teardown 은 벽시계 `time` 에서 뺀 나머지). `tools/junit_report.py` 가 단계 합(setup·call·teardown), 모듈별 상위, 정규화 지표(시험 벽시계 합 ÷ 본문 CPU 합; `--step-seconds` 로 pytest 단계 시간을 주면 그것도)를 낸다. PR 요약이 칸마다 싣는다.
- `tools/pytest_probe.py`(로컬·수동, CI 기본 경로에 넣지 않는다): 연결 계측(질의 종류·단계·모양별 건수·시간), fixture 별 자기 몫과 질의 수, 함수 범위 `autouse` fixture 의 시험당 고정 비용, 시험 앞 시간. `PYTHONPATH=../tools pytest -p pytest_probe` 로 켜면 터미널 요약과 `probe.json` 이 나온다.
- 데모 웹 칸은 Playwright JSON 보고서(`playwright-report.json`)를 `tools/playwright_report.py` 로 프로젝트·spec 별 합으로 요약해 PR 요약에 싣는다.
- 납품 묶음 칸은 묶음 만들기 명령별 시간(`KIT_VENDOR_TIMING_LOG`)과 컨테이너 두 개의 단계 시각(`demo-check.sh` 의 `[단계]` 줄, `KIT_VENDOR_LOG`)을 PR 요약에 싣는다.
- 한 칸의 시간은 한 run 으로 판정하지 않는다. 같은 tip 의 전체 행렬을 세 번(자동 1 + 재실행 2) 돌려 칸별 최악 값을 쓴다.

## 시험 앞 시간

- DB 칸의 apt 설치(HarfBuzz 부분집합, 문서 렌더러 전용)는 시험 시작 앞에서 기다리지 않는다. conftest 의 문(`_await_documents_runtime`)이 문서 렌더러 자식을 처음 띄우는 자리(`render._env()`, 자식을 띄우는 세 곳 모두)에서 상태 파일(`KIT_TEST_APT_STATUS`, CI 는 `$RUNNER_TEMP/apt.status`)을 기다린다 — 그 사이 다른 시험이 먼저 돈다. 설치가 실패했거나 120초 안에 끝나지 않으면 그 자리의 시험이 실패한다(조용히 느린 글꼴 길로 넘어가지 않는다).
- 미리 띄운 렌더러(forkserver)는 뒷 스레드가 띄운다 — 문을 지나야 하므로 apt 가 끝난 뒤에 뜬다.

## transactional 시험의 teardown

`transaction=True` 시험은 끝에 전 테이블 flush(+ post_migrate)를 돌던 것을 **그 시험이 쓴 표만 비운다**(conftest `fast_flush`, PostgreSQL·MySQL).

- 쓴 표는 시험 중 모든 연결(스레드 연결 포함)의 `execute_wrapper` 가 INSERT·UPDATE·DELETE 문에서 모은다. 비우기는 `DELETE FROM`(PostgreSQL 은 한 트랜잭션, MySQL 은 외래 키 확인을 잠시 끈다) — 시퀀스는 되돌리지 않는다(전체 flush 도 같다).
- 시작 때 이미 행이 있던 표(ContentType·권한·전역 역할·마이그레이션 자료)는 시험이 쓰면 전체 flush 로 돌아간다. 전체 flush 뒤에는 시작 상태를 다음 시험에서 다시 잰다.
- 해석 못 한 문장(DDL·COPY·WITH 문 등)·여러 DB·`reset_sequences`·`serialized_rollback`·`available_apps` 도 전체 flush 로 돌아간다.
- 비운 뒤 확인 질의 하나(표마다: 시작 때 빈 표는 행 없음, 행이 있던 표는 같은 행 수)가 어긋나면 — 추적이 놓친 쓰기 — 전체 flush 로 돌아간다.
- `KIT_TEST_FULL_FLUSH=1` 이면 이 방식을 끈다(비교·진단용). 요약 줄 「transactional teardown — 쓴 표만 N · 전체 flush M」 이 칸마다 남는다.
- 새 방식과 전체 flush 의 뒤 상태(표별 행 수)는 `django/tests/test_fast_flush.py` 가 대조한다. 한 가지 다른 점: 전체 flush 는 post_migrate 가 다시 안 만드는 마이그레이션 자료(`kit_core_opssettings` 한 행)를 지운다 — 새 방식은 쓰지 않은 그 행을 그대로 둔다.

## 시험당 고정 비용·실시간 기다림

- 모든 시험이 치르는 `autouse` fixture 는 시험당 0.1ms 안쪽이어야 한다(`pytest_probe` 의 「시험당 상시 고정 비용」으로 잰다). 세션에 한 번이면 되는 것(빠른 해시 설정)은 세션 fixture 로, 건마다 새로 열던 별도 연결(보안 기록 지우기)은 세션 동안 열어 둔다.
- 만료·기다림을 시험하는 계약 시험은 고정 `sleep` 을 두지 않는다. 프로세스 안 백엔드(상태 캐시 `db`·`memory`, 잠금 `memory`)는 가짜 시계(`tests/state_backends.py` `ManualClock`·`manual_clock`·`pass_time`)로 시간을 돌려 기다리지 않고, 서버 시계를 쓰는 백엔드(Redis, `db` 잠금의 타이머)는 실제 시간을 사건(값이 사라짐·잡힘)으로 기다린다. 「기다리는 쪽이 아직 못 끝냈다」를 보일 때는 서버의 잠금 대기(`wait_blocked`)를 사건으로 삼는다.
