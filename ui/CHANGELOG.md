# 변경 기록 — @sandcorp-kit/ui

## 0.1.0 (미출시)

- 타입 다섯 토큰(`themes/t1-classic…t5-mobile`), Tailwind 프리셋, `styles.css`.
- `AppShell` 뼈대 다섯(sidebar·topnav·iconbar·tree-tabs·bottom-tabs), 스코프로 메뉴 거르기.
- 목록·상세(K22): `createKitClient`(세션·CSRF), `DataTable`·`FilterBar`·`ExportButton`·`Form`·`Timeline`·`StatusBadge`.
- 대시보드·자동화·가져오기(K23): `StatTile`·`TrendChart`·`TaskList`·`AiSummaryCard`·`NextActionBox`·
  `ConnectionList`·`RuleCard`·`RunLog`·`AiBadge`·`ImportWizard`, `FilterBar` 의 기간 칸·AI 검색 칸,
  `periodFilter`, `client.upload`.
- 접근성(K23, axe 심각 0): `muted` 색을 `--kit-fg` 70% 로(바탕 위 4.5:1), t2 `--kit-nav-fg` `#6b7079`,
  `AiBadge` 바탕을 `--kit-surface` 로, `RunLog` 탭 패널 안에 목록을 둔다.
- 시각 기준선 `ui/visual/baseline/<타입>-<화면>.png`(데모 화면 넷 × 타입 다섯, 차이 ≤ 0.5%).
