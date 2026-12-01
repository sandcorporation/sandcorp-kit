import { expect, type Page } from "@playwright/test";

export const PASSWORD = "demo-pass-1234";

export async function signIn(page: Page, username: string, next = "/"): Promise<void> {
  await page.goto(`/login?next=${encodeURIComponent(next)}`);
  await page.getByLabel("아이디").fill(username);
  await page.getByLabel("비밀번호").fill(PASSWORD);
  await page.getByRole("button", { name: "로그인" }).click();
  await expect(page.getByRole("navigation", { name: "주 메뉴" })).toBeVisible();
}

/** 문서 전체와 가로 스크롤 상자 어디에도 넘침이 없다(M8 판정 ③). */
export async function expectNoHorizontalOverflow(page: Page): Promise<void> {
  const overflow = await page.evaluate(() => {
    const root = document.documentElement;
    const out: string[] = [];
    if (root.scrollWidth > root.clientWidth)
      out.push(`document ${root.scrollWidth}>${root.clientWidth}`);
    return out;
  });
  expect(overflow).toEqual([]);
}

/** 콘솔 오류를 모은다(M8 판정 ⑤). */
export function collectConsoleErrors(page: Page): string[] {
  const errors: string[] = [];
  page.on("console", (message) => {
    if (message.type() === "error") errors.push(message.text());
  });
  page.on("pageerror", (error) => errors.push(error.message));
  return errors;
}
