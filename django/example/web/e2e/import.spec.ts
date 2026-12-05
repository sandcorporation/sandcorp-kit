import { expect, test } from "@playwright/test";
import { collectConsoleErrors, expectNoHorizontalOverflow, signIn } from "./support";

test("원장: 엑셀 올리기 → 오류 미리보기·오류 파일 → 정상 줄만 확정", async ({ page }, info) => {
  const errors = collectConsoleErrors(page);
  await signIn(page, "director", "/students");
  const wizard = page.getByRole("region", { name: "수강생 일괄 등록" });
  // 타입마다 다른 연락처(`fixtures/students-t<번호>.xlsx`) — 같은 파일을 두 번 확정하면 서버가 막는다.
  // 둘째 줄은 이름이 `<b>나쁜 줄</b>`·연락처 「전화 없음」·없는 수업.
  const file = `e2e/fixtures/students-t${info.project.name.charAt(1)}.xlsx`;
  await wizard.getByLabel("파일").setInputFiles(file);
  await wizard.getByRole("button", { name: "올리기" }).click();
  await expect(wizard.getByText("전체 2 · 정상 1 · 오류 1")).toBeVisible();
  const table = wizard.getByRole("table", { name: "오류" });
  await expect(table.getByRole("cell", { name: "연락처" })).toBeVisible();
  // 서버 값은 글자로만 그린다.
  await expect(wizard.locator("b")).toHaveCount(0);

  const download = page.waitForEvent("download");
  await wizard.getByRole("button", { name: "오류 파일 내려받기" }).click();
  expect((await download).suggestedFilename()).toMatch(/\.xlsx$/);

  await wizard.getByLabel("정상 줄만").check();
  await wizard.getByRole("button", { name: "확정" }).click();
  await expect(wizard.getByRole("button", { name: "다른 파일 올리기" })).toBeVisible();
  await expectNoHorizontalOverflow(page);
  expect(errors).toEqual([]);
});

test("강사: 목록 읽기 권한이 없다", async ({ page }) => {
  await signIn(page, "teacher", "/students");
  await expect(page.getByText("수강생 목록을 볼 권한이 없습니다")).toBeVisible();
  await expect(page.getByRole("region", { name: "수강생 일괄 등록" })).toHaveCount(0);
});
