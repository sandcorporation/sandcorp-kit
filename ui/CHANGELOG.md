# 변경 기록 — @sandcorp-kit/ui

## 0.1.0 (미출시)

- 로그아웃(#377): `client.logout()` 이 제공자 로그아웃 주소(200 `end_session_url`) 또는 `null`(204)을 돌려준다 — 주소가 있으면 앱이 사용자를 거기로 보낸다.
- 타입 다섯 토큰(`themes/t1-classic…t5-mobile`), Tailwind 프리셋, `styles.css`.
- `AppShell` 뼈대 다섯(sidebar·topnav·iconbar·tree-tabs·bottom-tabs), 스코프로 메뉴 거르기.
- 목록·상세(K22): `createKitClient`(세션·CSRF), `DataTable`·`FilterBar`·`ExportButton`·`Form`·`Timeline`·`StatusBadge`.
- 대시보드·자동화·가져오기(K23): `StatTile`·`TrendChart`·`TaskList`·`AiSummaryCard`·`NextActionBox`·
  `ConnectionList`·`RuleCard`·`RunLog`·`AiBadge`·`ImportWizard`, `FilterBar` 의 기간 칸·AI 검색 칸,
  `periodFilter`, `client.upload`.
- 접근성(K23, axe 심각 0): `muted` 색을 `--kit-fg` 70% 로(바탕 위 4.5:1), t2 `--kit-nav-fg` `#6b7079`,
  `AiBadge` 바탕을 `--kit-surface` 로, `RunLog` 탭 패널 안에 목록을 둔다.
- 시각 기준선 `ui/visual/baseline/<타입>-<화면>.png`(데모 화면 넷 × 타입 다섯, 차이 ≤ 0.5%).
- 이동·응답 순서: `sameOriginPath`(바깥 이동 대상은 같은 출처의 길만 — `AppShell` 기본 이동·`TaskList` 링크),
  `latestGate`·`useLatestGate`(늦게 온 옛 응답 버리기).
- `ExportButton`: 서버가 `reason` 을 요구하면(개인정보 열, K30) 사유 칸을 열어 그 사유로 다시 요청한다.
- 패키지: `publishConfig` 를 조직 비공개 레지스트리(GitHub Packages, restricted)로, tgz 에서 stories·fixtures 를 뺀다.
- 대시보드·모바일(W05): `TrendChart` 를 상자 폭에 맞춰 다시 그린다(축 글자 12px, 끝 날짜 안쪽).
  `DataTable` 은 `bottom-tabs` 안에서 카드 목록(`layout` 으로 바꿈), `useKitShell()`. 탭바 `h-16` 과 본문 아래 여백
  (탭바 + safe-area + 1rem), 뿌리에 `break-keep`·`break-words`.
- 화면 다듬기(W04): 메뉴 아이콘을 선 SVG(`MenuIcon`, 이름 여덟)로, t2 위 메뉴 알약 `h-9`·위아래 여백, `--kit-on-accent`·`color-scheme`(t3 dark),
  상태 배지 회색 바탕 `kit-chip`, 검색·AI 칸 자리표시와 흰 바탕 AI 칸, 날짜 칸을 `YYYY-MM-DD` 글자 칸(`DateField`)으로.
- 사람 읽는 표시(W03): `Timeline` 은 서버 `action_label`·`labels`·`shown` 을 그리고 빈→빈 줄을 빼며, ISO 시각 값은
  지역 시각 `MM. DD. HH:mm`, AI 제안 번호는 툴팁. 행위자 줄은 빈 이름을 빼고 같은 글자를 한 번만(`AI · AI` → `AI`). `ConnectionList`·`RuleCard`·`RunLog` 는 서버 이름(`label`·
  `*_label`)과 권한 범위(`abilities`)를 그리고 코드는 툴팁으로.
