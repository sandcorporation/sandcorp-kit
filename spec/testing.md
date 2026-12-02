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
