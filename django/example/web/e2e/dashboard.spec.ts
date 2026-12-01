import { expect, test } from "@playwright/test";
import { collectConsoleErrors, expectNoHorizontalOverflow, signIn } from "./support";

test("원장: 숫자·추이·할 일 → 요약 만들기, 할 일에서 목록으로", async ({ page }) => {
  const errors = collectConsoleErrors(page);
  await signIn(page, "director");
  await expect(page.getByRole("region", { name: "확정 대기" })).toContainText("3");
  await expect(
    page.getByRole("img", { name: /^날짜별 예약 2026-11-01~2026-11-28 합계 5$/ }),
  ).toBeVisible();
  await expect(page.getByText(/^AI 초안 승인 대기 \d+건$/)).toBeVisible();

  // 오늘 요약은 씨앗부터 있다(세 줄은 visual.spec 이 본다). 다시 만들면 새 요약이 대신한다
  // (fake 는 프롬프트를 되돌린다).
  await expect(page.locator("[data-ai-draft]")).toBeVisible();
  await page.getByRole("button", { name: "요약 만들기" }).click();
  await expect(page.locator("[data-ai-draft]")).toHaveText(/^2026-11-28 수업 예약 현황/);

  await page.getByRole("listitem").filter({ hasText: "확정 대기 예약" }).getByRole("link").click();
  await expect(page).toHaveURL(/\/bookings\?status=requested$/);
  await expect(page.getByRole("button", { name: "신청" })).toHaveAttribute("aria-pressed", "true");
  await expectNoHorizontalOverflow(page);
  expect(errors).toEqual([]);
});

test("열람자: 서버가 뺀 AI 할 일은 없다", async ({ page }) => {
  await signIn(page, "viewer");
  await expect(page.getByText(/확정 대기 예약/)).toBeVisible();
  await expect(page.getByText(/AI 초안 승인 대기/)).toHaveCount(0);
});
