import { expect, test } from "@playwright/test";
import {
  collectConsoleErrors,
  expectNoHorizontalOverflow,
  expectNoSeriousA11y,
  signIn,
} from "./support";

test("원장: 상품 → 장바구니 → 주문 → 내 주문", async ({ page }, info) => {
  const errors = collectConsoleErrors(page);
  await signIn(page, "director", "/shop");
  await expect(page.getByRole("heading", { name: "상품" })).toBeVisible();
  const pen = page.getByRole("listitem").filter({ hasText: "볼펜" }).first();
  await pen.getByRole("button", { name: "담기" }).click();
  await expect(page.getByText("볼펜 1개를 담았습니다")).toBeVisible();
  await expectNoHorizontalOverflow(page);
  await expectNoSeriousA11y(page);
  await page.screenshot({ path: `test-results/commerce-${info.project.name}-shop.png` });

  await page
    .getByRole("navigation", { name: "주 메뉴" })
    .getByRole("link", { name: "장바구니" })
    .click();
  await expect(page).toHaveURL(/\/cart$/);
  await expect(page.getByText(/합계/)).toBeVisible();
  await expectNoSeriousA11y(page);
  await page.screenshot({ path: `test-results/commerce-${info.project.name}-cart.png` });

  await page.getByRole("button", { name: "주문하기" }).click();
  await expect(page).toHaveURL(/\/orders\?placed=/);
  await expect(
    page.locator("[aria-current]").filter({ hasText: "결제 대기" }).first(),
  ).toBeVisible();
  await expectNoHorizontalOverflow(page);
  await expectNoSeriousA11y(page);
  await page.screenshot({ path: `test-results/commerce-${info.project.name}-orders.png` });
  expect(errors).toEqual([]);
});
