import { expect, test } from "@playwright/test";
import { collectConsoleErrors, expectNoHorizontalOverflow, signIn } from "./support";

const SHELL: Record<string, string> = {
  "t1-classic": "sidebar",
  "t2-minimal": "topnav",
  "t3-dark": "iconbar",
  "t4-dense": "tree-tabs",
  "t5-mobile": "bottom-tabs",
};

test("로그인 없이 대시보드 → 로그인 화면", async ({ page }) => {
  await page.goto("/");
  await expect(page).toHaveURL(/\/login\?next=%2F$/);
});

test("원장: 빈 대시보드가 이 타입의 뼈대로", async ({ page }, info) => {
  const errors = collectConsoleErrors(page);
  await signIn(page, "director");
  const root = page.locator("[data-kit-shell]");
  await expect(root).toHaveAttribute("data-kit-theme", info.project.name);
  await expect(root).toHaveAttribute("data-kit-shell", SHELL[info.project.name] ?? "");
  await expect(page.getByRole("heading", { name: "대시보드" })).toBeVisible();
  const nav = page.getByRole("navigation", { name: "주 메뉴" });
  await expect(nav.getByRole("link", { name: "자동화" })).toBeVisible();
  await expect(nav.getByRole("link", { name: "대시보드" })).toHaveAttribute("aria-current", "page");
  await expectNoHorizontalOverflow(page);
  expect(errors).toEqual([]);
});

test("열람자: 서버가 준 스코프 밖 메뉴는 없다", async ({ page }) => {
  await signIn(page, "viewer");
  const nav = page.getByRole("navigation", { name: "주 메뉴" });
  await expect(nav.getByRole("link", { name: "예약" })).toBeVisible();
  await expect(nav.getByRole("link", { name: "자동화" })).toHaveCount(0);
  await expect(nav.getByRole("link", { name: "수강생" })).toHaveCount(0);
  // 메뉴를 숨겨도 서버가 막는다.
  const status = await page.evaluate(async () => {
    const r = await fetch("/kit/ai/rules", { headers: { "X-Tenant": "hanbit" } });
    return r.status;
  });
  expect(status).toBe(403);
});

test("로그아웃", async ({ page }) => {
  await signIn(page, "viewer");
  await page.getByRole("button", { name: "로그아웃" }).click();
  await expect(page).toHaveURL(/\/login/);
  await page.goto("/");
  await expect(page).toHaveURL(/\/login/);
});
