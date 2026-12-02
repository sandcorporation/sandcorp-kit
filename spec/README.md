# 언어 중립 규약

`spec/` 가 정본이다. 언어 구현은 `vectors/` 의 적합성 시험을 통과해야 한다.

| 자리 | 내용 |
|---|---|
| `modules/<모듈>.md` | 데이터 모델·인터페이스·이벤트 |
| `vectors/<모듈>/*.json` | 적합성 시험 벡터(입력→기대 출력) |
| `schema/tables.json` | 키트 표·열·종류·제약(Django 모델에서 뽑은 기록). Spring 이전 파일(Flyway)이 같은 표를 만드는지 `SchemaContractTest` 가 맞춘다 |
| `openapi/` | HTTP 규약(목록 쿼리·오류·AI 승인·엑셀 가져오기) |
| `events.md` | 이벤트 이름·본문 목록 |

## 구현

| 구현 | 자리 | 벡터 실행 |
|---|---|---|
| Django | `django/` | `django/tests/test_vectors_*.py` |
| Spring(Kotlin) | `spring/` | `spring/conformance` 의 `Vectors` 로 읽는 `spring/kit-*/src/test/**/*VectorsTest.kt` |

벡터는 모양을 바꾸지 않는다(`vectors/README.md`). 사례 이름은 `name`, 없으면 `why` 를 쓴다(`core/event-key.json`).
`excel` 칸 보정처럼 어느 모듈이 맡는 사례는 그 모듈의 구현 티켓에서 같은 파일로 시험한다(`core/phone.json#excel` — sheets).
