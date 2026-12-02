import { expect, type Locator, type Page, test } from "@playwright/test";
import {
  collectConsoleErrors,
  expectLaidOut,
  expectNoHorizontalOverflow,
  expectNoSeriousA11y,
  signInThroughForm,
  themeOf,
} from "./support";

// M8 판정 — 화면 넷 × 타입 다섯. 씨앗 그대로(고정 시각 `DEMO_NOW`)인 자료를 원장으로 찍는다.
// 기준선은 `ui/visual/baseline/<타입>-<화면>.png`. 처음 한 번 대표가 시안과 대조해 승인한다.

async function capture(page: Page, name: string, required: readonly Locator[]): Promise<void> {
  const theme = themeOf(test.info().project.name);
  await page.evaluate(() => document.fonts.ready);
  await expectLaidOut(page, [page.getByRole("navigation", { name: "주 메뉴" }), ...required]);
  await expectNoHorizontalOverflow(page);
  await expectNoSeriousA11y(page);
  if (theme === "t5-mobile") {
    // 전체 페이지 캡처는 고정 탭바를 첫 화면 높이에 박는다 — 창을 문서 높이로 늘려 맨 아래에 둔다.
    const height = await page.evaluate(() => document.documentElement.scrollHeight);
    await page.setViewportSize({ width: 390, height });
    // 배율 2(기기 화소)로 저장한다 — 폭 780px.
    await expect(page).toHaveScreenshot(`${theme}-${name}.png`, { scale: "device" });
    return;
  }
  await expect(page).toHaveScreenshot(`${theme}-${name}.png`, { fullPage: true });
}

test("대시보드", async ({ page }) => {
  const errors = collectConsoleErrors(page);
  await signInThroughForm(page, "director");
  await expect(page.getByRole("region", { name: "확정 대기" })).toBeVisible();
  await capture(page, "dashboard", [
    page.getByRole("heading", { name: "대시보드", level: 1 }),
    page.getByRole("heading", { name: "AI 요약" }),
    // 씨앗의 오늘 요약(이상 징후 세 줄) — 채운 카드가 기준선에 담긴다.
    page.getByText(/^확정 대기 3건이 모두/),
    page.getByRole("button", { name: "요약 만들기" }),
    page.getByRole("region", { name: "확정 대기" }),
  ]);
  expect(errors).toEqual([]);
});

test("대시보드 — AI 요약 빈 상태", async ({ page }, info) => {
  test.skip(themeOf(info.project.name) !== "t1-classic", "빈 상태는 한 타입에서 한 장");
  await page.route("**/api/dashboard", async (route) => {
    const response = await route.fetch();
    await route.fulfill({ response, json: { ...(await response.json()), summary: null } });
  });
  await signInThroughForm(page, "director");
  await expect(page.getByText("오늘 요약이 없습니다")).toBeVisible();
  await capture(page, "dashboard-empty", [
    page.getByRole("heading", { name: "AI 요약" }),
    page.getByRole("button", { name: "요약 만들기" }),
  ]);
});

test("예약 목록", async ({ page }) => {
  const errors = collectConsoleErrors(page);
  await signInThroughForm(page, "director", "/bookings");
  const table = page.getByRole("table", { name: "예약 목록" });
  await expect(table.getByRole("link", { name: "가*****김" })).toBeVisible();
  await capture(page, "list", [
    page.getByRole("heading", { name: "예약", level: 1 }),
    page.getByRole("searchbox", { name: "검색" }),
    page.getByRole("button", { name: "검색", exact: true }),
    page.getByLabel("시작일"),
    page.getByRole("textbox", { name: "AI 검색" }),
    page.getByRole("button", { name: "만료" }),
    page.getByRole("button", { name: "엑셀 내보내기" }),
    table.getByRole("columnheader", { name: /학생/ }),
  ]);
  // 상태 배지(M8 ② 필수 요소).
  const badge = table.getByRole("row").nth(1).locator("[data-tone]");
  await badge.scrollIntoViewIfNeeded();
  await expect(badge).toHaveText(/^(신청|확정|취소|만료)$/);
  await expectLaidOut(page, [page.getByRole("navigation", { name: "주 메뉴" }), badge]);
  await expectNoHorizontalOverflow(page);
  expect(errors).toEqual([]);
});

test("예약 상세", async ({ page }) => {
  const errors = collectConsoleErrors(page);
  await signInThroughForm(page, "director", "/bookings");
  await page
    .getByRole("table", { name: "예약 목록" })
    .getByRole("link", { name: "가*****김" })
    .click();
  await expect(page.getByRole("list", { name: "처리 이력" })).toBeVisible();
  await capture(page, "detail", [
    page.getByRole("heading", { name: /^예약 \d+$/, level: 1 }),
    page.getByLabel("메모"),
    page.getByRole("button", { name: "저장" }),
  ]);
  expect(errors).toEqual([]);
});

test("자동화", async ({ page }) => {
  const errors = collectConsoleErrors(page);
  await signInThroughForm(page, "director", "/automation");
  const tabs = page.getByRole("tablist", { name: "실행 기록" });
  await expect(tabs.getByRole("tab", { name: "승인 대기 3" })).toBeVisible();
  await capture(page, "automation", [
    page.getByRole("heading", { name: "AI 자동화", level: 1 }),
    page.getByRole("article", { name: "신규 예약 분류" }),
    page.getByRole("switch", { name: "신규 예약 분류 켜기" }),
  ]);
  expect(errors).toEqual([]);
});
