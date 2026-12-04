import { expect, type Page, test } from "@playwright/test";
import {
  collectConsoleErrors,
  expectNoHorizontalOverflow,
  expectNoSeriousA11y,
  signIn,
} from "./support";

// 눈으로 볼 화면 그림 — `KIT_E2E_SHOTS=1` 일 때만 남긴다(CI 는 시험마다 세 장을 찍느라 시간이 든다).
async function shot(page: Page, project: string, name: string): Promise<void> {
  if (process.env.KIT_E2E_SHOTS === "1")
    await page.screenshot({ path: `test-results/commerce-${project}-${name}.png` });
}

test("원장: 상품 → 장바구니 → 주문 → 내 주문", async ({ page }, info) => {
  const errors = collectConsoleErrors(page);
  await signIn(page, "director", "/shop");
  await expect(page.getByRole("heading", { name: "상품" })).toBeVisible();
  const pen = page.getByRole("listitem").filter({ hasText: "볼펜" }).first();
  await pen.getByRole("button", { name: "담기" }).click();
  await expect(page.getByText("볼펜 1개를 담았습니다")).toBeVisible();
  await expectNoHorizontalOverflow(page);
  await expectNoSeriousA11y(page);
  await shot(page, info.project.name, "shop");

  await page
    .getByRole("navigation", { name: "주 메뉴" })
    .getByRole("link", { name: "장바구니" })
    .click();
  await expect(page).toHaveURL(/\/cart$/);
  await expect(page.getByText(/합계/)).toBeVisible();
  await expectNoSeriousA11y(page);
  await shot(page, info.project.name, "cart");

  await page.getByRole("button", { name: "주문하기" }).click();
  await expect(page).toHaveURL(/\/orders\?placed=/);
  await expect(
    page.locator("[aria-current]").filter({ hasText: "결제 대기" }).first(),
  ).toBeVisible();
  await expectNoHorizontalOverflow(page);
  await expectNoSeriousA11y(page);
  await shot(page, info.project.name, "orders");
  expect(errors).toEqual([]);
});
