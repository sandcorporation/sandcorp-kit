import { defineConfig, devices } from "@playwright/test";

// 타입 다섯 × Next 서버 하나씩(`KIT_THEME` 는 요청 때 읽는다). Django 는 하나를 같이 쓴다.
const THEMES = ["t1-classic", "t2-minimal", "t3-dark", "t4-dense", "t5-mobile"] as const;
const DJANGO_PORT = 8765;
const port = (i: number) => 3101 + i;
const origins = THEMES.map((_, i) => `http://localhost:${port(i)}`).join(",");

export default defineConfig({
  testDir: "e2e",
  timeout: 30_000,
  expect: { timeout: 5_000 },
  fullyParallel: false,
  workers: 1,
  forbidOnly: !!process.env.CI,
  retries: 0,
  reporter: process.env.CI ? [["list"], ["html", { open: "never" }]] : "list",
  use: { trace: "retain-on-failure", locale: "ko-KR", timezoneId: "Asia/Seoul" },
  projects: THEMES.map((theme, i) => ({
    name: theme,
    use: {
      ...(theme === "t5-mobile"
        ? { ...devices["Desktop Chrome"], viewport: { width: 390, height: 844 }, hasTouch: true }
        : { ...devices["Desktop Chrome"], viewport: { width: 1440, height: 900 } }),
      baseURL: `http://localhost:${port(i)}`,
    },
  })),
  webServer: [
    {
      command: "./e2e/serve-django.sh",
      url: `http://127.0.0.1:${DJANGO_PORT}/healthz`,
      env: { DJANGO_PORT: String(DJANGO_PORT), DEMO_WEB_ORIGINS: origins },
      timeout: 120_000,
      reuseExistingServer: false,
    },
    ...THEMES.map((theme, i) => ({
      command: `npx next start -p ${port(i)}`,
      url: `http://localhost:${port(i)}/login`,
      env: { KIT_THEME: theme, DJANGO_URL: `http://127.0.0.1:${DJANGO_PORT}` },
      timeout: 60_000,
      reuseExistingServer: false,
    })),
  ],
});
