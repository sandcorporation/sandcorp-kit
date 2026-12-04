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

test("고객: 수량을 잇달아 바꾸면 늦게 온 옛 장바구니가 새 값을 덮지 않는다", async ({ page }) => {
  await signIn(page, "director", "/shop");
  const pen = page.getByRole("listitem").filter({ hasText: "볼펜" }).first();
  await pen.getByRole("button", { name: "담기" }).click();
  await expect(page.getByText("볼펜 1개를 담았습니다")).toBeVisible();
  await page.goto("/cart");
  const quantity = page.getByRole("spinbutton", { name: /볼펜.*수량/ });
  await expect(quantity).toBeVisible();

  // 첫 요청(3개)은 서버가 먼저 처리하되 답만 붙잡아 두고, 둘째(2개)가 먼저 도착하게 한다.
  let release: () => void = () => {};
  const held = new Promise<void>((resolve) => {
    release = resolve;
  });
  let fetched: () => void = () => {};
  const firstProcessed = new Promise<void>((resolve) => {
    fetched = resolve;
  });
  let calls = 0;
  let done: () => void = () => {};
  const answered = new Promise<void>((resolve) => {
    done = resolve;
  });
  await page.route("**/kit/commerce/cart/items/*", async (route) => {
    calls += 1;
    if (calls > 1) {
      await firstProcessed;
      await route.continue();
      return;
    }
    const response = await route.fetch();
    fetched();
    await held;
    await route.fulfill({ response });
    done();
  });
  await quantity.fill("3");
  await quantity.blur();
  await quantity.fill("2");
  await quantity.blur();
  await expect(page.getByText("합계 2,000원")).toBeVisible();
  release();
  await answered;
  await page.evaluate(() => new Promise((resolve) => requestAnimationFrame(resolve)));
  await expect(page.getByText("합계 2,000원")).toBeVisible();
});
