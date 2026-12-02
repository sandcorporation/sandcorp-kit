import { expect, type Page, test } from "@playwright/test";
import { expectNoHorizontalOverflow, signIn } from "./support";

// 표시 규칙(W05 V4·V6)을 화면마다 건다 — 규칙이 한 화면에만 걸리는 꼴을 막는다.
const SCREENS = [
  { name: "대시보드", path: "/", ready: (p: Page) => p.getByRole("region", { name: "확정 대기" }) },
  {
    name: "예약 목록",
    path: "/bookings",
    ready: (p: Page) => p.getByRole("link", { name: "가*****김" }),
  },
  { name: "수강생", path: "/students", ready: (p: Page) => p.getByRole("heading", { level: 1 }) },
  {
    name: "자동화",
    path: "/automation",
    ready: (p: Page) => p.getByRole("tablist", { name: "실행 기록" }),
  },
] as const;

for (const screen of SCREENS) {
  test(`${screen.name}: 낱말 단위 줄바꿈·가로 넘침 없음·탭바가 본문 끝을 덮지 않음`, async ({
    page,
  }, info) => {
    await signIn(page, "director", screen.path);
    await expect(screen.ready(page).first()).toBeVisible();
    const main = page.getByRole("main");
    await expect(main).toHaveCSS("word-break", "keep-all");
    await expectNoHorizontalOverflow(page);
    if (info.project.name !== "t5-mobile") return;
    await page.evaluate(() => window.scrollTo(0, document.documentElement.scrollHeight));
    const covered = await page.evaluate(() => {
      const nav = document.querySelector("nav[aria-label='주 메뉴']") as HTMLElement;
      const top = nav.getBoundingClientRect().top;
      return Array.from(document.querySelectorAll<HTMLElement>("main *"))
        .filter((el) => {
          const r = el.getBoundingClientRect();
          return el.checkVisibility() && r.height > 1 && r.width > 1 && r.bottom > top + 0.5;
        })
        .map((el) => `${el.tagName.toLowerCase()} "${(el.textContent ?? "").slice(0, 20)}"`);
    });
    expect(covered).toEqual([]);
  });
}

test("자동화: 실행 기록 제목은 낱자 단위로 꺾이지 않는다", async ({ page }) => {
  await signIn(page, "director", "/automation");
  const heading = page.getByRole("heading", { name: "실행 기록" });
  await expect(heading).toHaveCSS("word-break", "keep-all");
  const lines = await heading.evaluate((el) => {
    const range = document.createRange();
    range.selectNodeContents(el);
    return new Set(Array.from(range.getClientRects()).map((r) => Math.round(r.top))).size;
  });
  expect(lines).toBe(1);
});

test("대시보드: 차트 축 글자는 10px 이상, 끝 날짜는 그림 안", async ({ page }) => {
  await signIn(page, "director");
  const chart = page.getByRole("img", { name: /^날짜별 예약/ });
  await expect(chart).toBeVisible();
  const measured = await chart.evaluate((svg) => {
    const box = svg.getBoundingClientRect();
    const texts = Array.from(svg.querySelectorAll("text")).map((t) => t.getBoundingClientRect());
    return {
      minHeight: Math.min(...texts.map((r) => r.height)),
      overRight: Math.max(...texts.map((r) => r.right)) - box.right,
      overLeft: box.left - Math.min(...texts.map((r) => r.left)),
    };
  });
  expect(measured.minHeight).toBeGreaterThanOrEqual(10);
  expect(measured.overRight).toBeLessThanOrEqual(0);
  expect(measured.overLeft).toBeLessThanOrEqual(0);
});

test("예약 목록: 모바일은 카드, PC 는 표", async ({ page }, info) => {
  await signIn(page, "director", "/bookings");
  const table = page.getByRole("table", { name: "예약 목록" });
  await expect(table.getByRole("link", { name: "가*****김" })).toBeVisible();
  const mobile = info.project.name === "t5-mobile";
  await expect(table).toHaveCSS("display", mobile ? "block" : "table");
  await expect(page.getByRole("combobox", { name: "정렬" })).toHaveCount(mobile ? 1 : 0);
  if (mobile) {
    // 선택 칸과 제목이 겹치지 않는다.
    const card = table.getByRole("row").filter({ hasText: "가*****김" });
    const check = await card.getByRole("checkbox").boundingBox();
    const title = await card.getByRole("link").boundingBox();
    expect(check && title && check.x + check.width <= title.x).toBe(true);
    // 카드 안 값이 모두 화면 폭 안이다.
    const cells = table.getByRole("cell");
    for (const cell of await cells.all()) {
      const box = await cell.boundingBox();
      if (box && box.width > 1) expect(box.x + box.width).toBeLessThanOrEqual(390.5);
    }
  }
});
