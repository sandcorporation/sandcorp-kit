import { defineConfig, devices, type Project } from "@playwright/test";

// 타입 다섯 × Next 서버 하나씩(`KIT_THEME` 는 요청 때 읽는다). Django 는 하나를 같이 쓴다.
const ALL_THEMES = ["t1-classic", "t2-minimal", "t3-dark", "t4-dense", "t5-mobile"] as const;
type Theme = (typeof ALL_THEMES)[number];
// `KIT_THEMES=t1-classic,t2-minimal` 이면 그 타입만 돈다(서버도 그것만 띄운다). 납품 묶음 시험이
// 모드마다 타입을 나눠 돈다 — 타입 다섯 전부·시각 기준선은 키트 저장소 `web` 잡이 본다.
const picked = (process.env.KIT_THEMES ?? "")
  .split(",")
  .map((t) => t.trim())
  .filter(Boolean);
const bad = picked.filter((t) => !(ALL_THEMES as readonly string[]).includes(t));
if (bad.length > 0) throw new Error(`KIT_THEMES 에 없는 타입: ${bad.join(", ")}`);
const THEMES: readonly Theme[] = picked.length
  ? ALL_THEMES.filter((t) => picked.includes(t))
  : ALL_THEMES;
const DJANGO_PORT = 8765;
// CI 는 Django(마이그레이션·씨앗)를 설치와 겹쳐 미리 띄운다(`KIT_E2E_DJANGO_UP=1`, pr-check.yml `web`).
const djangoUp = process.env.KIT_E2E_DJANGO_UP === "1";
// CI 는 Next 서버 다섯도 빌드 직후 미리 띄운다(`KIT_E2E_NEXT_UP=1`) — 떠 있는 서버를 받는다.
const nextUp = process.env.KIT_E2E_NEXT_UP === "1";
// 시험마다 새 브라우저 컨텍스트 대신 한 컨텍스트를 비워서(쿠키·저장소·가로채기·창 크기) 다시 쓴다 —
// Playwright 의 컨텍스트 재사용 모드. HTTP·코드 캐시가 남아 화면마다 JS 를 다시 받고 컴파일하지 않는다.
// 앱은 쿠키 말고 브라우저 저장소를 쓰지 않는다. 워커는 프로젝트마다 따로라 타입·창 설정이 섞이지 않는다.
process.env.PW_TEST_REUSE_CONTEXT ??= "1";
// 포트는 타입마다 고정이다(일부만 돌려도 같다).
const port = (theme: Theme) => 3101 + ALL_THEMES.indexOf(theme);
const origins = THEMES.map((theme) => `http://localhost:${port(theme)}`).join(",");
// 시각 기준선은 키트 저장소 안에서만 잰다. 납품 묶음 시험(고객 저장소 꼴)은 `KIT_VISUAL=0`.
const visual = process.env.KIT_VISUAL !== "0";

export default defineConfig({
  testDir: "e2e",
  // 시험 하나 3초, 재시도 없음, 일꾼 하나. 넘으면 한도를 올리지 않고 원인을 줄인다.
  timeout: 3_000,
  fullyParallel: false,
  workers: 1,
  forbidOnly: !!process.env.CI,
  retries: 0,
  // CI 는 JSON 도 남긴다 — 프로젝트·spec 별 시간 합을 PR 요약에 적는다(tools/playwright_report.py, #192).
  reporter: process.env.CI
    ? [["list"], ["html", { open: "never" }], ["json", { outputFile: "playwright-report.json" }]]
    : "list",
  // 흔적은 실패한 시험만 남기되 화면·DOM 스냅샷은 싣지 않는다(동작·네트워크·콘솔만) — 스냅샷을 모두 찍으면 시험마다
  // CPU 가 든다(잡 3분 안, #241). 실패 화면은 `screenshot` 한 장이 대신한다.
  use: {
    // 127.0.0.1·localhost 밖의 이름 풀이는 바로 실패시킨다 — 시험이 바깥 망에 기대거나 거기서 기다리지 않는다.
    launchOptions: {
      args: ["--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1, EXCLUDE localhost"],
    },
    trace: { mode: "retain-on-failure", snapshots: false, screenshots: false },
    screenshot: "only-on-failure",
    locale: "ko-KR",
    timezoneId: "Asia/Seoul",
  },
  // 시각 기준선(M8 판정 ①, `ui/visual/baseline/<타입>-<화면>.png`). 씨앗 그대로일 때 찍도록
  // 캡처 프로젝트를 먼저 돌리고, 자료를 바꾸는 시나리오 프로젝트는 그 뒤에 돈다.
  snapshotPathTemplate: "../../../ui/visual/baseline/{arg}{ext}",
  expect: {
    timeout: 5_000,
    // 비율 허용치는 넓은 장에서 작은 영역 변화를 덮는다 — 화소 수로 둔다. 로컬과 CI 는 같은 브라우저
    // (@playwright/test 판의 chromium headless shell, `npx playwright install --only-shell chromium`)와 같은
    // 글꼴(`FONTCONFIG_FILE=$(../../../tools/pw-fonts.sh ~/.cache/kit-pw-fonts)` — 그 판 Playwright 이미지
    // `mcr.microsoft.com/playwright:v<판>-noble` 의 글꼴 패키지·설정만 보인다)로 찍는다.
    toHaveScreenshot: { maxDiffPixels: 30, threshold: 0.2, animations: "disabled" },
  },
  projects: THEMES.flatMap((theme): Project[] => {
    const use = {
      ...(theme === "t5-mobile"
        ? {
            ...devices["Desktop Chrome"],
            viewport: { width: 390, height: 844 },
            deviceScaleFactor: 2,
            hasTouch: true,
          }
        : { ...devices["Desktop Chrome"], viewport: { width: 1440, height: 900 } }),
      baseURL: `http://localhost:${port(theme)}`,
    };
    const scenario = { name: theme, testIgnore: "visual.spec.ts", use };
    if (!visual) return [scenario];
    return [
      { name: `visual-${theme}`, testMatch: "visual.spec.ts", use },
      { ...scenario, dependencies: THEMES.map((t) => `visual-${t}`) },
    ];
  }),
  webServer: [
    {
      command: "./e2e/serve-django.sh",
      url: `http://127.0.0.1:${DJANGO_PORT}/healthz`,
      env: { DJANGO_PORT: String(DJANGO_PORT), DEMO_WEB_ORIGINS: origins },
      timeout: 120_000,
      reuseExistingServer: djangoUp,
    },
    ...THEMES.map((theme) => ({
      command: `npx next start -p ${port(theme)}`,
      url: `http://localhost:${port(theme)}/login`,
      env: { KIT_THEME: theme, DJANGO_URL: `http://127.0.0.1:${DJANGO_PORT}` },
      timeout: 60_000,
      reuseExistingServer: nextUp,
    })),
  ],
});
