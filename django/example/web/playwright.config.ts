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
// 포트는 타입마다 고정이다(일부만 돌려도 같다).
const port = (theme: Theme) => 3101 + ALL_THEMES.indexOf(theme);
const origins = THEMES.map((theme) => `http://localhost:${port(theme)}`).join(",");
// 시각 기준선은 키트 저장소 안에서만 잰다. 납품 묶음 시험(고객 저장소 꼴)은 `KIT_VISUAL=0`.
const visual = process.env.KIT_VISUAL !== "0";

export default defineConfig({
  testDir: "e2e",
  timeout: 30_000,
  fullyParallel: false,
  workers: 1,
  forbidOnly: !!process.env.CI,
  retries: 0,
  reporter: process.env.CI ? [["list"], ["html", { open: "never" }]] : "list",
  use: { trace: "retain-on-failure", locale: "ko-KR", timezoneId: "Asia/Seoul" },
  // 시각 기준선(M8 판정 ①, `ui/visual/baseline/<타입>-<화면>.png`). 씨앗 그대로일 때 찍도록
  // 캡처 프로젝트를 먼저 돌리고, 자료를 바꾸는 시나리오 프로젝트는 그 뒤에 돈다.
  snapshotPathTemplate: "../../../ui/visual/baseline/{arg}{ext}",
  expect: {
    timeout: 5_000,
    // 비율 허용치는 넓은 장에서 작은 영역 변화를 덮는다 — 화소 수로 둔다. 로컬과 CI 는 같은
    // Playwright 이미지(`mcr.microsoft.com/playwright:v<@playwright/test 판>-noble`)에서 찍는다.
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
      reuseExistingServer: false,
    },
    ...THEMES.map((theme) => ({
      command: `npx next start -p ${port(theme)}`,
      url: `http://localhost:${port(theme)}/login`,
      env: { KIT_THEME: theme, DJANGO_URL: `http://127.0.0.1:${DJANGO_PORT}` },
      timeout: 60_000,
      reuseExistingServer: false,
    })),
  ],
});
