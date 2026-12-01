# 언어 중립 규약

`spec/` 가 정본이다. 언어 구현은 `vectors/` 의 적합성 시험을 통과해야 한다. 설계 전체는 [`../docs/design.md`](../docs/design.md).

| 자리 | 내용 |
|---|---|
| `modules/<모듈>.md` | 데이터 모델·인터페이스·이벤트 |
| `vectors/<모듈>/*.json` | 적합성 시험 벡터(입력→기대 출력) |
| `openapi/` | HTTP 규약(목록 쿼리·오류·AI 승인·엑셀 가져오기) |
| `events.md` | 이벤트 이름·본문 목록 |
