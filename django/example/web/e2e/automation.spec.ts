import { expect, test } from "@playwright/test";
import { collectConsoleErrors, expectNoHorizontalOverflow, PASSWORD, signIn } from "./support";

test("원장: 규칙 끄고 켜기는 새로고침해도 남는다", async ({ page }) => {
  const errors = collectConsoleErrors(page);
  await signIn(page, "director", "/automation");
  await expect(page.getByRole("article")).toHaveCount(4);
  // V2 — 규칙 단계·연결 도구·실행 기록은 사람 읽는 이름, 코드는 툴팁.
  const absent = page.getByRole("article", { name: "결석 연락 초안" });
  await expect(absent).toContainText("결석 처리 시");
  await expect(absent).toContainText("AI가 결석 연락 문안 작성");
  await expect(absent).toContainText("보호자에게 결석 연락 발송");
  const tools = page.getByRole("heading", { name: /연결된 도구/ }).locator("..");
  await expect(tools).toContainText("이메일");
  await expect(tools).toContainText("권한 범위");
  await expect(tools).not.toContainText(/configured|notify|\bfake\b|\bemail\b/);
  await expect(page.locator("main")).not.toContainText(
    /booking\.(absent|unpaid|created|daily)|\[fake\]/,
  );
  const toggle = page.getByRole("switch", { name: "일일 요약 켜기" });
  await expect(toggle).toHaveAttribute("aria-checked", "true");
  await toggle.click();
  await expect(toggle).toHaveAttribute("aria-checked", "false");
  await page.reload();
  await expect(toggle).toHaveAttribute("aria-checked", "false");
  await toggle.click();
  await expect(toggle).toHaveAttribute("aria-checked", "true");

  await page.getByRole("tab", { name: /^자동 처리/ }).click();
  await expect(page.getByRole("tabpanel", { name: "자동 처리" }).getByRole("listitem")).toHaveCount(
    3,
  );
  await expectNoHorizontalOverflow(page);
  expect(errors).toEqual([]);
});

test("강사: 자동화 메뉴·스위치·실행 기록이 없다", async ({ page }) => {
  await signIn(page, "teacher");
  await expect(
    page.getByRole("navigation", { name: "주 메뉴" }).getByRole("link", { name: "자동화" }),
  ).toHaveCount(0);
  await page.goto("/automation");
  await expect(page.getByRole("heading", { name: "AI 자동화" })).toBeVisible();
  await expect(page.getByRole("switch")).toHaveCount(0);
  await expect(page.getByRole("tablist", { name: "실행 기록" })).toHaveCount(0);
});

// 미납 초안은 씨앗에 셋뿐이라 승인·반려는 한 타입에서만 한다.
test("주인: 반려(비밀번호 다시 확인) → 승인 → 상세에서 초안 다시 올리기", async ({
  page,
}, info) => {
  test.skip(info.project.name !== "t1-classic", "씨앗 초안 셋을 한 번만 쓴다");
  await signIn(page, "owner", "/automation");
  const row = (name: string) =>
    page
      .getByRole("tabpanel")
      .getByRole("listitem")
      .filter({ hasText: `가상 학생 ${name}` })
      .filter({ hasText: "미납" });

  await row("강").getByRole("button", { name: "반려" }).click();
  await row("강").getByLabel("반려 사유").fill("직접 연락");
  await row("강").getByRole("button", { name: "반려 확정" }).click();
  const reauth = page.getByLabel("비밀번호 다시 확인");
  if (await reauth.isVisible().catch(() => false)) {
    await reauth.fill(PASSWORD);
    await page.getByRole("button", { name: "확인" }).click();
  }
  await expect(row("강").getByText("반려", { exact: true })).toBeVisible();

  await row("박").getByRole("button", { name: "승인" }).click();
  await expect(row("박").getByText(/^(처리됨|승인)$/)).toBeVisible();
  await expect(page.getByRole("tab", { name: /^승인 대기/ })).toHaveText("승인 대기 1");

  await page.goto("/bookings?status=requested");
  await page
    .getByRole("table", { name: "예약 목록" })
    .getByRole("link", { name: "가상 학생 강" })
    .click();
  const next = page.getByRole("region", { name: "AI 추천 다음 행동" });
  await next.getByRole("button", { name: "초안 만들기" }).click();
  await expect(next.getByText(/승인 대기에 올렸습니다/)).toBeVisible();
  await expect(next.getByRole("button", { name: "초안 만들기" })).toHaveCount(0);

  await page.goto("/automation");
  await expect(page.getByRole("tab", { name: /^승인 대기/ })).toHaveText("승인 대기 2");
});

test("열람자: 자동화 API 를 한꺼번에 불러도 모두 403(감사 기록 경합으로 500 없음)", async ({
  page,
}) => {
  await signIn(page, "viewer");
  const statuses = await page.evaluate(async () => {
    const paths = ["/kit/ai/rules", "/kit/ai/connections"];
    const calls = Array.from({ length: 8 }, (_, i) =>
      fetch(paths[i % 2] ?? "", { headers: { "X-Tenant": "hanbit" } }).then((r) => r.status),
    );
    return Promise.all(calls);
  });
  expect(statuses).toEqual(Array(8).fill(403));
});
