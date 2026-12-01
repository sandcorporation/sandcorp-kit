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

| 변수 | t1-classic | t2-modern | t3-dark | t4-dense | t5-mobile |
|---|---|---|---|---|---|
| `--kit-bg` | `#f4f6f9` | `#fafaf9` | `#0f172a` | `#eef1f5` | `#f4f4f5` |
| `--kit-surface` | `#ffffff` | `#ffffff` | `#1e293b` | `#ffffff` | `#ffffff` |
| `--kit-fg` | `#1f2937` | `#18181b` | `#e2e8f0` | `#111827` | `#18181b` |
| `--kit-accent` | `#1d4ed8` | `#6d28d9` | `#38bdf8` | `#0f766e` | `#15803d` |
| `--kit-accent-2` | `#0369a1` | `#be185d` | `#c4b5fd` | `#b45309` | `#c2410c` |
| `--kit-radius` | `6px` | `12px` | `8px` | `2px` | `16px` |
| `--kit-row-h` | `44px` | `48px` | `40px` | `32px` | `56px` |
| `--kit-font-size` | `14px` | `14px` | `14px` | `13px` | `16px` |
| `--kit-shadow` | 얕음 | 넓음 | 테두리 | 없음 | 얕음 |

Tailwind 프리셋은 `kit-bg`·`kit-surface`·`kit-fg`·`kit-muted`·`kit-line`·`kit-accent`·`kit-accent-2` 색, `rounded-kit`,
`shadow-kit`, `h-kit-row`·`min-h-kit-row`, `min-h-touch`·`min-w-touch`(44px), `text-kit`, `font-kit`(Pretendard) 를 준다.
`kit-muted`·`kit-line` 은 `--kit-fg` 와 `--kit-surface` 에서 `color-mix` 로 만든다.

## 뼈대 `AppShell`

| 타입 | `variant` | 모양 |
|---|---|---|
| t1-classic | `sidebar` | 왼쪽 메뉴 |
| t2-modern | `topnav` | 위 가로 메뉴 |
| t3-dark | `iconbar` | 왼쪽 아이콘 막대(이름은 `aria-label`·`title`) |
| t4-dense | `tree-tabs` | 왼쪽 나무 + 하위 탭, 잎 앞 아홉에 `Alt+1…9` 단축키 표시·이동 |
| t5-mobile | `bottom-tabs` | 아래 탭 최대 다섯, 누를 곳 44×44px 이상(390px 폭 기준) |

- 메뉴는 데이터다: `{ key, label, href, scope?, icon?, children? }`.
- 메뉴는 서버가 준 실효 스코프(`GET /kit/perm/me/`, [`perm.md`](perm.md) 「화면 메뉴」)로 거른다. 스코프 판단은
  [`vectors/perm/scopes.json`](../vectors/perm/scopes.json) 의 `grammar`·`has` 와 같다. 숨김은 표시일 뿐 — 권한은 서버가 길마다 판단한다.
- 지금 화면 메뉴에 `aria-current="page"`. 주 메뉴 `navigation` 이름은 「주 메뉴」(문자열 주입 `strings`).

## 화면 규칙

- 서버 값은 모두 글자로 그린다(React 텍스트 노드). HTML 로 끼워 넣는 자리는 없다.
- 화면은 서버가 내준 필드·권한만 그린다. 숨김 필드를 클라이언트에서 가리는 것에 기대지 않는다.
- 세션 쓰기 요청은 `csrftoken` 쿠키 값을 `X-CSRFToken` 로 보낸다([`auth.md`](auth.md) 「세션」). 테넌트는 `X-Tenant`.
- 컴포넌트에 자기 설명 문구를 넣지 않는다. 빈 상태·오류·되돌릴 수 없는 동작 경고만. 한국어 기본, 문자열 주입 가능.

## 데모

`django/example/web`(Next.js) — `KIT_THEME=t1-classic…t5-mobile`. `/kit/*`·`/api/*` 는 Django 로 넘긴다(같은 출처, `DJANGO_URL` 은 빌드 때).
`manage.py demo_seed` 가 「한빛수학학원」과 직원(owner·director·teacher·viewer)을 만든다.
브라우저 시나리오: 로그인 없이 → 로그인 화면, 원장 로그인 → 이 타입 뼈대의 빈 대시보드, 열람자 → 스코프 밖 메뉴 없음(직접 불러도 403), 로그아웃.

## 시험

- 단위(Vitest): 스코프 벡터, 토큰 아홉 × 타입 다섯, 뼈대 다섯, 메뉴 거르기, 단축키, XSS(서버 값 글자로).
- Storybook 타입 5 × 컴포넌트 스냅샷(`ui/test/stories.test.tsx`).
- 데모 브라우저(Playwright): 타입마다 Next 서버 하나, 1440×900·t5 390×844.
