import { expect, test } from "@playwright/test";
import {
  collectConsoleErrors,
  expectNoHorizontalOverflow,
  signIn,
  signInThroughForm,
} from "./support";

test("원장: 예약 목록 — 연락처 열·검색·상태 칩·엑셀 내보내기", async ({ page }) => {
  const errors = collectConsoleErrors(page);
  await signIn(page, "director", "/bookings");
  const table = page.getByRole("table", { name: "예약 목록" });
  await expect(table.getByRole("columnheader", { name: "연락처" })).toBeVisible();
  await expect(table.getByRole("columnheader", { name: /상태/ })).toBeVisible();

  await page.getByRole("searchbox", { name: "검색" }).fill("0105");
  await page.getByRole("button", { name: "검색", exact: true }).click();
  await expect(table.getByRole("row")).toHaveCount(2);
  await expect(table.getByRole("link", { name: "가*****정" })).toBeVisible();

  await page.getByRole("searchbox", { name: "검색" }).fill("");
  await page.getByRole("button", { name: "검색", exact: true }).click();
  await page.getByRole("button", { name: "만료" }).click();
  await expect(page.getByRole("button", { name: "만료" })).toHaveAttribute("aria-pressed", "true");
  await expect(table.getByRole("link", { name: "가*****조" })).toBeVisible();
  await expect(table.getByRole("row")).toHaveCount(2);

  const download = page.waitForEvent("download");
  await page.getByRole("button", { name: "엑셀 내보내기" }).click();
  // 개인정보 열이 든 목록이라 서버가 사유를 묻는다.
  await page.getByRole("textbox", { name: "내보내기 사유" }).fill("월말 정산");
  await page.getByRole("button", { name: "내려받기" }).click();
  expect((await download).suggestedFilename()).toMatch(/\.xlsx$/);

  await expectNoHorizontalOverflow(page);
  // 사유 없는 첫 요청의 400 한 건만 있다(서버가 사유를 묻는 응답).
  expect(errors.filter((text) => !/status of 400/.test(text))).toEqual([]);
  expect(errors.filter((text) => /status of 400/.test(text))).toHaveLength(1);
});

test("강사: 연락처 없는 목록 → 상세 메모 고치기 → 이력, 확정은 서버가 거부", async ({
  page,
}, info) => {
  await signIn(page, "teacher", "/bookings");
  const table = page.getByRole("table", { name: "예약 목록" });
  await expect(table.getByRole("columnheader", { name: "학생" })).toBeVisible();
  await expect(table.getByRole("columnheader", { name: "연락처" })).toHaveCount(0);
  await expect(page.getByText("010-0000-")).toHaveCount(0);

  await table.getByRole("link", { name: "가*****김" }).click();
  await expect(page.getByRole("heading", { name: /^예약 \d+$/ })).toBeVisible();
  await expect(page.getByText("연락처")).toHaveCount(0);

  const memo = `창가 ${info.project.name}`;
  await page.getByLabel("메모").fill(memo);
  await page.getByRole("button", { name: "저장" }).click();
  await expect(page.getByRole("status").filter({ hasText: "저장했습니다" })).toBeVisible();
  const history = page.getByRole("list", { name: "처리 이력" });
  await expect(history.getByRole("listitem").first()).toContainText(`→ ${memo}`);
  // V1 — 사람 읽는 동작·필드·값, 내부 코드·ISO 시각·빈→빈 줄 없음.
  await expect(history).toContainText("예약 수정");
  await expect(history).toContainText("상태: — → 신청");
  await expect(history).not.toContainText(/booking\.|requested|ai:proposal|T\d\d:\d\d:|— → —/);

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
  await signInThroughForm(page, "viewer", "/\\evil.example/x");
  expect(page.url()).toBe(`${baseURL}/`);
});

// 로그인 응답·me 는 가짜로 — 벡터마다 실제 로그인을 되풀이하지 않는다(이동 판단만 본다).
const NEXT_VECTORS: readonly (readonly [string, string])[] = [
  ["/\\evil.com", "/"],
  ["/\t/evil.com", "/"],
  ["/\n/evil.com", "/"],
  ["//evil.com", "/"],
  ["https://evil.com", "/"],
  ["/ok", "/ok"],
];

test("로그인 next 벡터 — 바깥 출처는 기본 경로로", async ({ page, baseURL }) => {
  await page.route("**/kit/auth/login/", (route) => route.fulfill({ json: { status: "ok" } }));
  await page.route("**/kit/perm/me/", (route) =>
    route.fulfill({ json: { tenant: null, scopes: [] } }),
  );
  const origin = new URL(baseURL ?? "").origin;
  for (const [next, want] of NEXT_VECTORS) {
    await page.goto(`/login?next=${encodeURIComponent(next)}`);
    await page.getByLabel("아이디").fill("viewer");
    await page.getByLabel("비밀번호").fill("x");
    await page.getByRole("button", { name: "로그인" }).click();
    // 판정은 착지한 주소뿐이다 — 착지 화면이 다 그려지기(load)까지 기다리지 않는다.
    await page.waitForURL((url) => url.pathname !== "/login", { waitUntil: "commit" });
    const landed = new URL(page.url());
    expect([JSON.stringify(next), landed.origin, landed.pathname]).toEqual([
      JSON.stringify(next),
      origin,
      want,
    ]);
  }
});

test("원장: 서버 fields 오류는 그 칸에 표시된다(M8 ⑤)", async ({ page }) => {
  await signIn(page, "director", "/bookings");
  await page.getByRole("table", { name: "예약 목록" }).getByRole("link").first().click();
  const memo = page.getByLabel("메모");
  // 화면 검사(zod)를 지나는 값을 보내되, 가는 길에 서버만 거부하는 값으로 바꾼다 — 실제 서버의
  // 400 `fields` 가 그 칸에 붙는지 본다.
  await page.route("**/api/bookings/*", (route) =>
    route.request().method() === "PATCH"
      ? route.continue({ postData: JSON.stringify({ memo: "가".repeat(201) }) })
      : route.fallback(),
  );
  await memo.fill("짧은 메모");
  await page.getByRole("button", { name: "저장" }).click();
  await expect(memo).toHaveAttribute("aria-invalid", "true");
  const describedBy = (await memo.getAttribute("aria-describedby")) ?? "";
  await expect(page.locator(`[id="${describedBy}"]`)).toHaveText("값이 올바르지 않습니다");
  await expect(page.getByRole("status").filter({ hasText: "저장했습니다" })).toHaveCount(0);
});

test("원장: 늦게 온 AI 검색 답은 그 뒤 손으로 바꾼 조건을 덮지 않는다", async ({ page }) => {
  await signIn(page, "director", "/bookings");
  const table = page.getByRole("table", { name: "예약 목록" });
  await expect(table.getByRole("link", { name: "가*****김" })).toBeVisible();
  let release: () => void = () => {};
  const held = new Promise<void>((resolve) => {
    release = resolve;
  });
  let done: () => void = () => {};
  const answered = new Promise<void>((resolve) => {
    done = resolve;
  });
  await page.route("**/api/bookings/search", async (route) => {
    await held;
    await route.fulfill({ json: { query: { q: "가상 학생 김" }, ai_run: "late" } });
    done();
  });
  await page.getByRole("textbox", { name: "AI 검색" }).fill("김 학생");
  await page.getByRole("button", { name: "AI 검색" }).click();
  await page.getByRole("searchbox", { name: "검색" }).fill("가상 학생 정");
  await page.getByRole("button", { name: "검색", exact: true }).click();
  await expect(table.getByRole("row")).toHaveCount(2);
  release();
  await answered;
  await page.evaluate(() => new Promise((resolve) => requestAnimationFrame(resolve)));
  await expect(page.getByRole("searchbox", { name: "검색" })).toHaveValue("가상 학생 정");
  await expect(table.getByRole("row")).toHaveCount(2);
  await expect(table.getByRole("link", { name: "가*****정" })).toBeVisible();
});

test("원장: 기간 칸과 AI 검색은 서버 조건으로 바뀐다", async ({ page }) => {
  await signIn(page, "director", "/bookings");
  const table = page.getByRole("table", { name: "예약 목록" });
  await page.getByLabel("시작일").fill("2026-11-04");
  await page.getByLabel("종료일").fill("2026-11-05");
  await expect(table.getByRole("row")).toHaveCount(4);
  await page.getByLabel("시작일").fill("");
  await page.getByLabel("종료일").fill("");

  // 조건으로 읽히지 않는 문장은 서버가 글자 검색(`q`)으로 돌린다 — 이름 검색 칸은 비워 둔다.
  await page.getByRole("textbox", { name: "AI 검색" }).fill("가상 학생 정");
  await page.getByRole("button", { name: "AI 검색" }).click();
  await expect(page.getByTestId("ai-condition")).toContainText("검색어 가상 학생 정");
  await expect(page.getByRole("searchbox", { name: "검색" })).toHaveValue("");
  await expect(table.getByRole("row")).toHaveCount(2);

  // 읽히는 문장(데모 가짜 AI)은 상태·기간 조건이 되고, 해제하면 전체 목록으로 돌아온다.
  await page.getByRole("textbox", { name: "AI 검색" }).fill("취소된 예약");
  await page.getByRole("button", { name: "AI 검색" }).click();
  await expect(page.getByTestId("ai-condition")).toContainText("상태 취소");
  await expect(table.getByRole("link", { name: "가*****정" })).toBeVisible();
  await expect(table.getByRole("row")).toHaveCount(2);
  await page.getByTestId("ai-condition").getByRole("button", { name: "해제" }).click();
  await expect(page.getByTestId("ai-condition")).toHaveCount(0);
});
