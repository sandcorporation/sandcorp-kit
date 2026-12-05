# sandcorp-kit

설계 명세 `docs/design.md` 가 정본이다. 크므로 `grep -n '^#'` 로 절을 찾아 범위만 읽는다. 명세와 어긋나야 하면 명세를 고치지 말고 PR 본문에 「명세와 다름」으로 적고 알린다. 티켓 표와 순서는 §6.

## 명령 (`django/` 에서)

```sh
uv sync                                  # 기본: Django 5.2 + 개발 도구
uv run pytest tests/<모듈>               # 바꾼 모듈의 시험만(예: tests/commerce). 한 파일은 tests/<모듈>/test_x.py -k name
uv run ruff check . ../tools && uv run ruff format --check . ../tools
uv run mypy                              # strict (../tools 포함)
uv run python ../tools/check_tenancy.py src example   # 테넌트 격리 AST 검사
```

- 새 시험은 test-speed-budget 스킬 「시험 짜는 법」을 따른다: 단위는 DB·네트워크·sleep 없이, DB 는 꼭 필요한 시험만, 공용 데이터는 한 번만 만든다, e2e 는 핵심 흐름만.
- 시험 전체와 지원 행렬은 로컬에서 돌리지 않고 PR 검사(`.github/workflows/pr-check.yml`)에 맡긴다.
- 모듈 폴더(`src/sandcorp_kit/<모듈>/`·`tests/<모듈>/`)만 바뀐 PR 은 DB 칸이 그 모듈과 그것을 쓰는 모듈(import 에서 뽑은 그래프, `tools/ci_gate.py`)·`tests/shared` 만 돈다. 코어·마이그레이션·공용(conftest·설정·`tests/shared`·`kit_testapp`·워크플로)이 걸리면 전체이고, main push 도 전체다. 데모 시나리오(`example/tests`)는 시험 파일이 import(example 앱 코드·시험 도우미·`demo_seed` 를 거쳐)로 닿는 키트 모듈이 그 걸린 모듈에 들 때만 그 파일이 돌고, example 앱 코드·설정(`django/example/`, 프런트 `web/` 제외)이 바뀌면 `example/tests` 전체와 example 앱을 import 하는 `tests/<모듈>/test_*.py` 파일이 돈다(`tests_graph`).
- 병합 조건: ready 뒤 마지막 tip 에서 전체 행렬 초록(필수 검사 `pr-check`). 초안 PR 은 가벼운 칸(PG16·MySQL 8.4·`extras none`·`ui`)과 경로에 걸린 Playwright·납품 묶음만 돈다 — 계획·판정은 `tools/ci_gate.py`.
- Actions 분은 run 마다 든다. 사슬 작업자는 티켓 경계에서만 push 한다(조각마다 push 하지 않는다).
- 기본 DB 는 SQLite 메모리(단위 시험만). `SKIP LOCKED`·잠금 시험은 PostgreSQL 에서 돈다. `DB_ENGINE=postgres|mysql` 과 `DB_NAME`·`DB_USER`·`DB_PASSWORD`·`DB_HOST`·`DB_PORT` 로 바꾸고, 드라이버는 `uv sync --group postgres|mysql`.
- 다른 Django 판: `uv sync --no-default-groups --group dev --group django61` 뒤 `uv run --no-sync …` (`django52`·`django60`·`django61` 은 서로 배타).

## 명령 (`ui/` 에서)

```sh
pnpm install --frozen-lockfile           # pnpm 판은 package.json 의 packageManager(corepack enable)
pnpm lint && pnpm typecheck && pnpm test
```

- 의존성 저장소는 기계마다 기본 하나(사용자 홈 아래)를 쓰고 워크트리는 거기서 링크·복제로 받는다. `store-dir`·`UV_CACHE_DIR` 를 저장소 안이나 워크트리별로 두지 않는다. 락파일은 `ui/pnpm-lock.yaml`(npm 락파일은 두지 않는다).
- 데모 프런트(`django/example/web`)와 고객 쪽 설치는 npm 그대로다(납품 규약 `spec/vendor.md`).

## 시험 시간 한도

- 시험 본문 CPU **1.0초**(`TEST_CPU_LIMIT`, CI 는 1.5, 0 이면 끔) — `django/conftest.py`. 조용한 기계의 목표는 0.5초.
- 시험 하나의 벽시계 10초(`pytest-timeout`, 멈춤 방지).
- 넘으면 한도를 올리지 말고 원인을 줄인다. 한도 변경은 저장소 주인의 결정이고, 시험별 예외는 두지 않는다. `sleep` 대신 사건을 기다린다.
- 느린 시험 찾기: `uv run pytest --junitxml=<경로>` (속성 `cpu_seconds`), `--durations=20`.
- 비밀번호를 해시하는 시험이 처음 생기면 시험에서만 `MD5PasswordHasher` 를 쓴다.

## 폴더

| 자리 | 내용 |
|---|---|
| `spec/` | 언어 중립 규약(정본). `modules/`·`vectors/<모듈>/`·`openapi/`·`events.md` |
| `django/src/sandcorp_kit/<모듈>/` | Python 배포물. 앱 라벨 `kit_<모듈>` |
| `django/tests/<모듈>/` | 모듈별 키트 단위·벡터 시험(src 와 같은 모양). 여러 모듈에 걸친 시험·저장소 검사·설정은 `tests/shared/`. 공용 도우미(`mcp_helpers.py`·`shared_rows.py` 등)·`settings.py`·`kit_testapp/` 는 `tests/` 바로 아래 |
| `django/example/` | 데모(booking-settlement), 시나리오 시험은 `example/tests/` |
| `tools/` | 저장소 검사 스크립트(`check_tenancy.py`). ruff·mypy 는 `django/` 설정을 쓴다 |
| `spring/`·`ui/`·`ops/` | 처음 쓰는 티켓에서 만든다(§1) |
| `rust/` | 자리만 |

## 규칙

- 티켓 완료 조건: 단위 시험 + 데모 시나리오 시험 + `spec/` 규약 갱신. 기반만 있는 코드를 두지 않는다(§6 머리).
- 시험·데모는 외부 계정 없이 `fake` 어댑터로 돈다.
- 비밀값·실제 호스트·도메인을 커밋하지 않는다.
- 키트의 런타임 의존성·extras 에 GPL/AGPL 을 넣지 않는다(§8). `mysql` 의존성 그룹(mysqlclient)은 시험 전용이다.

## git

이슈·명세·브랜치·커밋·PR 규칙은 project-bootstrap references/6-git-conventions.md 를 따른다.

예외:
- 사슬 브랜치는 `farrar142/sandcorp-kit-chain-<x>`.
- 판 태그 `django-vX.Y.Z`·`ui-vX.Y.Z` 를 찍으면 `release.yml` 이 release 를 만든다.
