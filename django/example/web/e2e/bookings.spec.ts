import { expect, test } from "@playwright/test";
import { collectConsoleErrors, expectNoHorizontalOverflow, signIn } from "./support";

test("원장: 예약 목록 — 연락처 열·검색·상태 칩·엑셀 내보내기", async ({ page }) => {
  const errors = collectConsoleErrors(page);
  await signIn(page, "director", "/bookings");
  const table = page.getByRole("table", { name: "예약 목록" });
  await expect(table.getByRole("columnheader", { name: "연락처" })).toBeVisible();
  await expect(table.getByRole("columnheader", { name: /상태/ })).toBeVisible();

  await page.getByRole("searchbox", { name: "검색" }).fill("0105");
  await page.getByRole("button", { name: "검색", exact: true }).click();
  await expect(table.getByRole("row")).toHaveCount(2);
  await expect(table.getByRole("link", { name: "가상 학생 정" })).toBeVisible();

  await page.getByRole("searchbox", { name: "검색" }).fill("");
  await page.getByRole("button", { name: "검색", exact: true }).click();
  await page.getByRole("button", { name: "만료" }).click();
  await expect(page.getByRole("button", { name: "만료" })).toHaveAttribute("aria-pressed", "true");
  await expect(table.getByRole("link", { name: "가상 학생 조" })).toBeVisible();
  await expect(table.getByRole("row")).toHaveCount(2);

  const download = page.waitForEvent("download");
  await page.getByRole("button", { name: "엑셀 내보내기" }).click();
  expect((await download).suggestedFilename()).toMatch(/\.xlsx$/);

  await expectNoHorizontalOverflow(page);
  expect(errors).toEqual([]);
});

test("강사: 연락처 없는 목록 → 상세 메모 고치기 → 이력, 확정은 서버가 거부", async ({
  page,
}, info) => {
  await signIn(page, "teacher", "/bookings");
  const table = page.getByRole("table", { name: "예약 목록" });
  await expect(table.getByRole("columnheader", { name: "학생" })).toBeVisible();
  await expect(table.getByRole("columnheader", { name: "연락처" })).toHaveCount(0);
  await expect(page.getByText("010-0000-")).toHaveCount(0);

  await table.getByRole("link", { name: "가상 학생 김" }).click();
  await expect(page.getByRole("heading", { name: /^예약 \d+$/ })).toBeVisible();
  await expect(page.getByText("연락처")).toHaveCount(0);

  const memo = `창가 ${info.project.name}`;
  await page.getByLabel("메모").fill(memo);
  await page.getByRole("button", { name: "저장" }).click();
  await expect(page.getByRole("status").filter({ hasText: "저장했습니다" })).toBeVisible();
  const history = page.getByRole("list", { name: "처리 이력" });
  await expect(history.getByRole("listitem").first()).toContainText(`→ ${memo}`);

  await page.getByLabel(/상태/).selectOption("confirmed");
  await page.getByRole("button", { name: "저장" }).click();
  await expect(page.getByRole("alert").filter({ hasText: "booking.confirm" })).toBeVisible();

  await page.reload();
  await expect(page.getByLabel("메모")).toHaveValue(memo);
  await expect(page.getByLabel(/상태/)).toHaveValue("requested");
  await expectNoHorizontalOverflow(page);
});

test("열람자: 상세는 읽기 전용, 이력 없음", async ({ page }) => {
  await signIn(page, "viewer", "/bookings");
  await page.getByRole("table", { name: "예약 목록" }).getByRole("link").first().click();
  await expect(page.getByRole("heading", { name: /^예약 \d+$/ })).toBeVisible();
  await expect(page.getByLabel("메모")).toBeDisabled();
  await expect(page.getByRole("button", { name: "저장" })).toHaveCount(0);
  await expect(page.getByRole("list", { name: "처리 이력" })).toHaveCount(0);
  await expect(page.getByRole("checkbox", { name: "모두 선택" })).toHaveCount(0);
});

test("로그인 next 는 같은 출처 길만 따른다", async ({ page, baseURL }) => {
  await signIn(page, "viewer", "//evil.example/x");
  expect(page.url()).toBe(`${baseURL}/`);
});

test("원장: 기간 칸과 AI 검색은 서버 조건으로 바뀐다", async ({ page }) => {
  await signIn(page, "director", "/bookings");
  const table = page.getByRole("table", { name: "예약 목록" });
  await page.getByLabel("시작일").fill("2026-11-04");
  await page.getByLabel("종료일").fill("2026-11-05");
  await expect(table.getByRole("row")).toHaveCount(4);
  await page.getByLabel("시작일").fill("");
  await page.getByLabel("종료일").fill("");

  // fake AI 는 조건을 못 읽으니 서버가 글자 검색(`q`)으로 돌린다.
  await page.getByRole("textbox", { name: "AI 검색" }).fill("가상 학생 정");
  await page.getByRole("button", { name: "AI 검색" }).click();
  await expect(page.getByRole("searchbox", { name: "검색" })).toHaveValue("가상 학생 정");
  await expect(table.getByRole("row")).toHaveCount(2);
});
