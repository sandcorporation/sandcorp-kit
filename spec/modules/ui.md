# ui — 관리자 UI 키트 (M8, npm `@sandcorp-kit/ui`)

React 19 + TypeScript + Tailwind 3.4. 화면은 HTTP 규약([`openapi/`](../openapi/))에만 묶인다 — 서버 언어(Django·Spring)를 가정하지 않는다.
Next.js App Router 에서 쓰되 Next 의존은 없다(라우터는 `link`·`onNavigate` 로 주입).

## 들여오기

```ts
import "@sandcorp-kit/ui/styles.css";          // 컴포넌트 클래스 + 타입 다섯의 변수 블록
import { preset } from "@sandcorp-kit/ui/preset"; // 고객 Tailwind 설정의 presets 에
import { theme } from "@sandcorp-kit/ui/themes/t1-classic"; // { name, shell, vars }
```

## 토큰

CSS 변수는 `[data-kit-theme="<타입>"]` 아래에 정의된다. `AppShell` 이 뿌리에 `data-kit-theme` 를 단다.
고객은 같은 선택자로 값을 덮어써 바꾼다(확장 지점 「테마 토큰 덮어쓰기」).

값은 시안 BRIEF 표에 「색 절제」 값을 덮은 것이다. 포인트 색은 타입마다 하나, `--kit-accent-2` 는 둘째 포인트가 아니라 보조 글자(회색)다.
명세 M8 의 아홉 변수에 시안에서 쓰는 여섯(`--kit-accent-soft`·`--kit-nav-bg`·`--kit-nav-fg`·`--kit-ok`·`--kit-warn`·`--kit-bad`)을 더했다.

| 변수 | t1-classic | t2-minimal | t3-dark | t4-dense | t5-mobile |
|---|---|---|---|---|---|
| `--kit-bg` | `#f5f7fa` | `#ffffff` | `#111418` | `#eef1f4` | `#f8fafc` |
| `--kit-surface` | `#ffffff` | `#ffffff` | `#1a1e24` | `#ffffff` | `#ffffff` |
| `--kit-fg` | `#1f2937` | `#111111` | `#e4e6e9` | `#1e2329` | `#1e2126` |
| `--kit-accent` | `#2f5d9e` | `#2f6f5e` | `#6b8fb3` | `#2e6b66` | `#b4532a` |
| `--kit-accent-2` | `#6b7280` | `#8a8f98` | `#a3a9b1` | `#66707a` | `#64748b` |
| `--kit-accent-soft` | `#eef1f5` | `#f0f3f2` | `#20252c` | `#eef1f1` | `#f5f1ee` |
| `--kit-nav-bg` / `--kit-nav-fg` | `#1e232b` / `#cbd5e1` | 흰 / `#8a8f98` | `#1a1e24` / `#8a9099` | 흰 / `#66707a` | 흰 / `#64748b` |
| `--kit-ok`·`--kit-warn`·`--kit-bad` | `#4f7a5a`·`#a0702e`·`#a54a44` | 같음 | `#7fa38a`·`#c2a06a`·`#c27c76` | 같음 | 같음 |
| `--kit-radius` | `6px` | `12px` | `10px` | `2px` | `16px` |
| `--kit-row-h` | `44px` | `52px` | `40px` | `32px` | `56px` |
| `--kit-font-size` | `14px` | `14px` | `13px` | `13px` | `16px` |
| `--kit-shadow` | 얕음 | 없음 | 테두리 | 없음 | 얕음 |
| `--kit-on-accent` | 흰 | 흰 | `#0b0d10` | 흰 | 흰 |
| `color-scheme` | light | light | dark | light | light |

포인트 바탕 위 글자는 `--kit-on-accent`(4.5:1 이상)다. 어두운 타입은 `color-scheme: dark` 로 날짜·선택 같은 기본 위젯도 어둡게 그린다.
상태 배지는 모든 타입에서 회색 바탕(`kit-chip`) + 점 하나(`--kit-ok`·`--kit-warn`·`--kit-bad`)로 구분한다. 그라데이션·둘째 포인트 색·색 테두리 카드는 쓰지 않는다.

Tailwind 프리셋은 `kit-bg`·`kit-surface`·`kit-fg`·`kit-muted`·`kit-line`·`kit-accent`·`kit-accent-2`·`kit-accent-soft`·`kit-on-accent`·`kit-chip`·`kit-nav`·`kit-nav-fg`·`kit-ok`·`kit-warn`·`kit-bad` 색, `rounded-kit`,
`shadow-kit`, `h-kit-row`·`min-h-kit-row`, `min-h-touch`·`min-w-touch`(44px), `text-kit`, `font-kit`(Pretendard) 를 준다.
`kit-muted`·`kit-line` 은 `--kit-fg` 와 `--kit-surface` 에서 `color-mix` 로 만든다.

## 뼈대 `AppShell`

| 타입 | `variant` | 모양 |
|---|---|---|
| t1-classic | `sidebar` | 왼쪽 메뉴 |
| t2-minimal | `topnav` | 위 가로 메뉴 |
| t3-dark | `iconbar` | 왼쪽 아이콘 막대(이름은 `aria-label`·`title`) |
| t4-dense | `tree-tabs` | 왼쪽 나무 + 하위 탭, 잎 앞 아홉에 `Alt+1…9` 단축키 표시·이동 |
| t5-mobile | `bottom-tabs` | 아래 탭 최대 다섯, 누를 곳 44×44px 이상(390px 폭 기준) |

- 메뉴는 데이터다: `{ key, label, href, scope?, icon?, children? }`. `icon` 은 키트 선 아이콘 이름(`home`·`calendar`·`users`·`bolt`·`shield`·`file`·`settings`·`list`)이고, 없거나 모르는 이름은 `list` 로 그린다. 글자 한 자로 대신하지 않는다.
- 뿌리(`kit-root`)는 `word-break: keep-all`·`overflow-wrap: break-word` — 한국어는 낱말 단위로 꺾는다.
- `bottom-tabs` 탭바는 높이 4rem(+ safe-area)이고, 본문 아래 여백은 탭바 + safe-area + 1rem 이다(본문 끝이 탭바에 덮이지 않는다).
  `useKitShell()` 이 둘러싼 뼈대를 알려 준다.
- 날짜 칸은 로캘과 무관하게 `YYYY-MM-DD` 글자 칸이다. 꼴이 맞을 때(또는 비웠을 때)만 바꿈을 알린다.
- 메뉴는 서버가 준 실효 스코프(`GET /kit/perm/me/`, [`perm.md`](perm.md) 「화면 메뉴」)로 거른다. 스코프 판단은
  [`vectors/perm/scopes.json`](../vectors/perm/scopes.json) 의 `grammar`·`has` 와 같다. 숨김은 표시일 뿐 — 권한은 서버가 길마다 판단한다.
- 지금 화면 메뉴에 `aria-current="page"`. 주 메뉴 `navigation` 이름은 「주 메뉴」(문자열 주입 `strings`).

## API 묶음 `createKitClient(baseUrl, auth)`

화면은 이 클라이언트만 쓴다. 모양은 [`openapi/core.yaml`](../openapi/core.yaml)(목록·오류)·[`audit.yaml`](../openapi/audit.yaml)(이력)·[`perm.yaml`](../openapi/perm.yaml)(`me`).

| `auth` | 싣는 것 |
|---|---|
| `{kind: "session", tenant?}` | 같은 출처 쿠키. 쓰기(`GET`·`HEAD`·`OPTIONS` 밖)는 `csrftoken` 쿠키를 `X-CSRFToken` 으로 — 쿠키가 없으면 `/kit/auth/csrf/` 를 먼저 부른다 |
| `{kind: "bearer", token, tenant?}` | `Authorization: Bearer`. 쿠키·CSRF 없음 |

- `tenant` 가 있으면 모든 요청에 `X-Tenant`.
- 실패 응답은 `KitApiError{status, error, message, fields}`. 오류 형식이 아닌 응답은 `error: "http_error"`.
- `list(path, {q, filter, sort, page, page_size})` — `filter` 값이 배열이면 쉼표로 잇는다(`filter[status__in]=a,b`).
- `download(path, query, {format})` — 목록과 같은 쿼리에서 쪽 인자를 빼고 보낸다. 파일 이름은 `Content-Disposition`.
- `timeline(type, id)` — `GET /kit/audit/<type>/<id>/` 의 `items`(오래된 것부터).

## 목록·상세 컴포넌트

| 컴포넌트 | 규칙 |
|---|---|
| `DataTable` | 열은 정의 가운데 **응답 줄에 키가 있는 것만** 그린다 — 읽을 수 없는 필드는 서버가 키째 빼므로 열도 없다. 정렬은 `sort` 값(`key`→`-key`)과 `aria-sort`, 선택·모두 선택, 열 숨김, 쪽 넘김(`total`·`page_size`), 빈 목록은 빈 상태 한 줄. 상태 열은 `StatusBadge`(회색 바탕 + 점). `layout` 생략 시 `bottom-tabs` 뼈대 안에서는 **카드 목록**(표 요소 그대로, 머리줄은 화면 밖 — 칸 차례 선택 → 첫 열(제목) → 배지 열 → 나머지, 정렬은 「정렬」 고르기 칸)이고 가로 스크롤 상자가 없다. |
| `BulkBar` | 고른 건수와 일괄 동작 단추. 고른 것이 없으면 그리지 않는다. |
| `FilterBar` | 검색(`q`, 제출 때)·칩(`chipFilter` — 하나면 `<경로>`, 여럿이면 `<경로>__in`). |
| `ExportButton` | 클라이언트 `download` 로 같은 쿼리를 내려받는다. 실패는 서버 `message` 를 글자로. |
| `Form` | **`initial`(서버 객체)에 키가 있는 칸만** 그린다. 필수 표시(`*`·`aria-required`), 바뀐 칸만 zod 로 검사해 보낸다. `KitApiError.fields` 는 그 칸 아래(`aria-invalid`), 칸이 없는 오류는 폼 위 `alert`. 서버 값이 달라지면 칸을 맞추고, 같은 값을 다시 읽으면 입력 중인 칸을 덮지 않는다. 칸 종류 text·textarea·number·money·date·select·phone. |
| `Timeline` | 최신이 위. `changes` 는 받은 것만, `ai_draft` 가 있으면 「AI 초안」 배지, 시각은 `Asia/Seoul`(주입 가능). |

## 화면 규칙

- 표시 규칙과 걸리는 입구(데모 e2e `display.spec.ts` 가 화면 넷 × 타입 다섯에 건다): 가로 넘침 없음(문서와 가로 스크롤 상자 모두), 낱말 단위 줄바꿈, t5 본문 끝이 탭바 위, `TrendChart` 는 상자 폭에 맞춰 다시 그려 축 글자 12px(10px 이상)·끝 날짜가 그림 안.

- 서버 값은 모두 글자로 그린다(React 텍스트 노드). HTML 로 끼워 넣는 자리는 없다.
- 화면은 서버가 내준 필드·권한만 그린다. 숨김 필드를 클라이언트에서 가리는 것에 기대지 않는다.
  스코프로 단추를 숨기는 것(데모의 읽기 전용 폼·이력 칸)은 표시일 뿐이고, 같은 쓰기는 서버가 거부한다.
- 세션 쓰기 요청은 `csrftoken` 쿠키 값을 `X-CSRFToken` 로 보낸다([`auth.md`](auth.md) 「세션」). 테넌트는 `X-Tenant`.
- 바깥에서 온 이동 대상(쿼리 `next`·`return_to`, 서버가 준 링크 `Task.href`, `AppShell` 기본 이동)은 `sameOriginPath(raw, fallback, origin)` 하나로 거른다: `new URL(raw, origin)` 의 origin 이 같고 `raw` 가 `/` 로 시작할 때만 그 길(경로·쿼리·조각), 아니면 `fallback`. `/\evil.com`·탭·개행이 섞인 길·`//evil.com`·`https://evil.com` 은 모두 `fallback`.
- 비동기로 목록·상세·필터를 불러오는 화면은 `useLatestGate()`(`latestGate`)로 마지막 요청의 응답만 쓴다 — 요청마다 `begin()`, 응답 때 `current()` 가 거짓이면 버린다. 사용자가 조건을 바꾸면 `begin()` 만 불러 진행 중인 응답을 무효로 한다.
- 컴포넌트에 자기 설명 문구를 넣지 않는다. 빈 상태·오류·되돌릴 수 없는 동작 경고만. 한국어 기본, 문자열 주입 가능.

## 데모

`django/example/web`(Next.js) — `KIT_THEME=t1-classic…t5-mobile`. `/kit/*`·`/api/*` 는 Django 로 넘긴다(같은 출처, `DJANGO_URL` 은 빌드 때).
`manage.py demo_seed` 가 「한빛수학학원」과 직원(owner·director·teacher·viewer), 수업 셋(「수학 1반」 담당 teacher)·가상 학생 일곱·예약 일곱을 만든다.

| 화면 | 길 | 쓰는 HTTP |
|---|---|---|
| 예약 목록 | `/bookings` | `GET /api/bookings`, `GET /api/bookings/export`, 일괄 취소 `PATCH /api/bookings/<id>` |
| 예약 상세 | `/bookings/<id>` | `GET`·`PATCH /api/bookings/<id>`, `GET /kit/audit/booking/<id>/`(`audit.read` 일 때) |
브라우저 시나리오: 로그인 없이 → 로그인 화면, 원장 로그인 → 이 타입 뼈대의 빈 대시보드, 열람자 → 스코프 밖 메뉴 없음(직접 불러도 403), 로그아웃.

## 시험

- 단위(Vitest): 스코프 벡터, 토큰 아홉 × 타입 다섯, 뼈대 다섯, 메뉴 거르기, 단축키, XSS(서버 값 글자로).
- Storybook 타입 5 × 컴포넌트 스냅샷(`ui/test/stories.test.tsx`).
- 데모 브라우저(Playwright): 타입마다 Next 서버 하나, 1440×900·t5 390×844.
