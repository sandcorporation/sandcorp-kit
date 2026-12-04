import { defineConfig, devices } from "@playwright/test";

// 공개 데모(K33 ④) 시험. `PUBLIC_URL` 이 있으면 그 공개 주소에 대해 돌고(서버를 띄우지 않는다),
// 없으면 공개 모드 Django(`e2e/serve-public.sh`) + Next 하나를 이 자리에서 띄운다.
const external = process.env.PUBLIC_URL;
const DJANGO_PORT = 8765;
const WEB_PORT = 3201;
const baseURL = external ?? `http://localhost:${WEB_PORT}`;
// CI(`web` 잡)는 이 Next 도 빌드 직후 미리 띄운다(`KIT_E2E_NEXT_UP=1`) — 떠 있는 서버를 받는다(#192).
const nextUp = process.env.KIT_E2E_NEXT_UP === "1";

export default defineConfig({
  testDir: "e2e-public",
  timeout: 3_000,
  fullyParallel: false,
  workers: 1,
  forbidOnly: !!process.env.CI,
  retries: 0,
  reporter: process.env.CI
    ? [["list"], ["html", { open: "never", outputFolder: "playwright-report-public" }]]
    : "list",
  use: {
    ...devices["Desktop Chrome"],
    viewport: { width: 1440, height: 900 },
    baseURL,
    // 바깥 주소(`PUBLIC_URL`)를 볼 때가 아니면 127.0.0.1·localhost 밖의 이름 풀이를 바로 실패시킨다.
    launchOptions: {
      args: external
        ? []
        : ["--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1, EXCLUDE localhost"],
    },
    trace: { mode: "retain-on-failure", snapshots: false, screenshots: false },
    screenshot: "only-on-failure",
    locale: "ko-KR",
    timezoneId: "Asia/Seoul",
  },
  expect: { timeout: 5_000 },
  webServer: external
    ? undefined
    : [
        {
          command: "./e2e/serve-public.sh",
          url: `http://127.0.0.1:${DJANGO_PORT}/healthz`,
          env: { DJANGO_PORT: String(DJANGO_PORT), DEMO_WEB_ORIGINS: baseURL },
          timeout: 180_000,
          reuseExistingServer: false,
        },
        {
          command: `npx next start -p ${WEB_PORT}`,
          url: `http://localhost:${WEB_PORT}/login`,
          env: {
            DEMO_PUBLIC: "1",
            KIT_THEME: "t1-classic",
            DJANGO_URL: `http://127.0.0.1:${DJANGO_PORT}`,
          },
          timeout: 60_000,
          reuseExistingServer: nextUp,
        },
      ],
});
