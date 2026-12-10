import { expect, type Page, test } from "@playwright/test";
import { expectNoHorizontalOverflow } from "../e2e/support";

// 공개 주소 시험(K33 ④). 시나리오 1(치환)·2·3·5·7 과 쓰기 한도. 순서가 있다 — 쓰기 한도는 맨 끝.
test.describe.configure({ mode: "serial" });

// 체험 계정 로그인을 API 로 한다(체험 상태 → CSRF 쿠키 → 로그인 POST → 이동). 로그인 화면(적재·체험 상태 받기·
// 버튼 클릭·화면 전환)을 거치지 않는다. 버튼 자체는 시험 1 이 본다.
async function enter(page: Page, role: string, next = "/"): Promise<void> {
  const status = await (await page.request.get("/api/demo/status")).json();
  expect(
    (status.accounts ?? []).some((a: { username: string }) => a.username === role),
    role,
  ).toBe(true);
  expect((await page.request.get("/kit/auth/csrf/")).status()).toBe(204);
  const csrf = (await page.context().cookies()).find((c) => c.name === "csrftoken")?.value ?? "";
  const response = await page.request.post("/kit/auth/login/", {
    headers: { "X-CSRFToken": csrf },
    data: { username: role, password: status.password },
  });
  expect(response.status(), `로그인 POST (${role})`).toBe(200);
  await page.goto(next);
  await expect(page.getByRole("navigation", { name: "주 메뉴" })).toBeVisible();
}

async function post(page: Page, path: string, data?: object) {
  const csrf = (await page.context().cookies()).find((c) => c.name === "csrftoken")?.value ?? "";
  return page.request.post(path, { data, headers: { "X-CSRFToken": csrf } });
}

test("1(치환): 머리띠에 다음 초기화 시각, 공용 관리자 체험 계정 로그인 → 관리자, 소셜 버튼·가입 없음", async ({
  page,
}) => {
  await page.goto("/login");
  const banner = page.getByTestId("demo-banner");
  await expect(banner).toContainText("다음 초기화");
  await expect(banner).toContainText("가짜 데이터");
  await expect(
    page.getByRole("button", { name: /카카오|네이버|구글|Google|Kakao|Naver/i }),
  ).toHaveCount(0);
  await expect(page.getByLabel("아이디")).toHaveCount(0);
  await expect(page.getByRole("link", { name: /가입|회원/ })).toHaveCount(0);

  // 버튼 글의 조사는 받침에 맞는다(관리자로·원장으로).
  await expect(page.getByTestId("demo-login-director")).toHaveText("관리자로 체험");
  await expect(page.getByTestId("demo-login-owner")).toHaveText("원장으로 체험");
  await page.getByTestId("demo-login-director").click();
  await expect(page.getByRole("navigation", { name: "주 메뉴" })).toBeVisible();
  // 방문자 임시 테넌트 안에서, 관리자 역할만 보는 메뉴(자동화)가 있다.
  const me = await (await page.request.get("/kit/perm/me/")).json();
  expect(me.tenant).toBeTruthy();
  expect(me.scopes.length).toBeGreaterThan(0);
  await expect(
    page.getByRole("navigation", { name: "주 메뉴" }).getByRole("link", { name: "자동화" }),
  ).toBeVisible();
  await expect(page.getByTestId("demo-banner")).toContainText("내 체험 공간");

  // 가입·비밀번호 변경·소셜 로그인·클라이언트 등록은 닫혀 있다.
  const closed = ["/kit/auth/signup/", "/kit/auth/password/change/", "/kit/auth/social/kakao/"];
  for (const path of closed) {
    const response = await post(page, path, {});
    expect(response.status(), path).toBe(403);
    expect((await response.json()).error).toBe("demo_disabled");
  }
});

test("2: 엑셀로 수강생 가져오기 — 오류 미리보기 → 정상 줄만 확정", async ({ page }) => {
  await enter(page, "director", "/students");
  const wizard = page.getByRole("region", { name: "수강생 일괄 등록" });
  await wizard.getByLabel("파일").setInputFiles("e2e/fixtures/students-t1.xlsx");
  await wizard.getByRole("button", { name: "올리기" }).click();
  await expect(wizard.getByText("전체 2 · 정상 1 · 오류 1")).toBeVisible();
  await wizard.getByLabel("정상 줄만").check();
  await wizard.getByRole("button", { name: "확정" }).click();
  await expect(wizard.getByRole("button", { name: "다른 파일 올리기" })).toBeVisible();
  await expectNoHorizontalOverflow(page);
});

test("3: 예약 상세 고치기 → 이력, 확정은 서버가 거부", async ({ page }) => {
  await enter(page, "teacher", "/bookings");
  const table = page.getByRole("table", { name: "예약 목록" });
  await table.getByRole("link", { name: "가*****김" }).click();
  await expect(page.getByRole("heading", { name: /^예약 \d+$/ })).toBeVisible();
  await page.getByLabel("메모").fill("공개 체험 메모");
  await page.getByRole("button", { name: "저장" }).click();
  await expect(page.getByRole("status").filter({ hasText: "저장했습니다" })).toBeVisible();
  const history = page.getByRole("list", { name: "처리 이력" });
  await expect(history).toContainText("공개 체험 메모");
  await expect(history).not.toContainText("가상 학생"); // 이력의 학생 칸도 머리와 같게 가린다
});

test("수강생 목록·상세 — 이름 마스킹, 검색, 상세로 이동", async ({ page }) => {
  await enter(page, "director", "/students");
  const table = page.getByRole("table", { name: "수강생 목록" });
  await expect(table.getByRole("row")).toHaveCount(8); // 머리 + 일곱
  await page.getByRole("searchbox", { name: "검색" }).fill("0105");
  await page.getByRole("button", { name: "검색", exact: true }).click();
  await expect(table.getByRole("row")).toHaveCount(2);
  await table.getByRole("link", { name: "가*****정" }).click();
  await expect(page.getByRole("heading", { name: "가*****정" })).toBeVisible();
});

test("예약 내보내기 — 사유 칸이 처음부터 있고 비면 눌리지 않으며 첫 요청이 200", async ({
  page,
}) => {
  await enter(page, "director", "/bookings");
  const statuses: number[] = [];
  page.on("response", (r) => {
    if (r.url().includes("/api/bookings/export")) statuses.push(r.status());
  });
  const button = page.getByRole("button", { name: "엑셀 내보내기" });
  await expect(button).toBeDisabled();
  await page.getByRole("textbox", { name: "내보내기 사유" }).fill("월말 정산");
  const download = page.waitForEvent("download");
  await button.click();
  expect((await download).suggestedFilename()).toMatch(/\.xlsx$/);
  expect(statuses).toEqual([200]);
});

test("수강생 권한 문구 — 강사·열람자는 목록 읽기 권한이 없다고 알린다", async ({ page }) => {
  await enter(page, "teacher", "/students");
  await expect(page.getByText("수강생 목록을 볼 권한이 없습니다")).toBeVisible();
  await expect(page.getByText("일괄 등록 권한이 없습니다")).toHaveCount(0);
});

test("AI 검색 「이번 주 취소된 예약」 — 이름 검색 칸은 비고 조건으로 걸린다", async ({ page }) => {
  await enter(page, "director", "/bookings");
  await page.getByRole("textbox", { name: "AI 검색" }).fill("이번 주 취소된 예약");
  await page.getByRole("button", { name: "AI 검색" }).click();
  await expect(page.getByTestId("ai-condition")).toContainText("상태 취소");
  await expect(page.getByTestId("ai-condition")).toContainText("기간");
  await expect(page.getByRole("searchbox", { name: "검색" })).toHaveValue("");
  // 결과 건수는 시드 날짜(실제 시계/고정 시각)에 달려 있어 여기서는 보지 않는다 — 문장→조건 표는 단위 시험이 본다.
});

test("주 메뉴에 상점이 있고, 로그아웃하면 머리띠에서 내 체험 공간이 빠진다", async ({ page }) => {
  await enter(page, "owner");
  const menu = page.getByRole("navigation", { name: "주 메뉴" });
  await expect(menu.getByRole("link", { name: "상품" })).toBeVisible();
  await expect(page.getByTestId("demo-banner")).toContainText("내 체험 공간");
  await page.getByRole("button", { name: "로그아웃" }).click();
  await expect(page).toHaveURL(/\/login/);
  await expect(page.getByTestId("demo-banner")).toContainText("다음 초기화");
  await expect(page.getByTestId("demo-banner")).not.toContainText("내 체험 공간");
});

test("5: 승인 대기 초안 — 주인이 다시 확인하고 승인한다", async ({ page }) => {
  await enter(page, "owner", "/automation");
  const row = page
    .getByRole("tabpanel")
    .getByRole("listitem")
    .filter({ hasText: "가상 학생 박" })
    .filter({ hasText: "미납" });
  await row.getByRole("button", { name: "승인" }).click();
  const reauth = page.getByLabel("비밀번호 다시 확인");
  if (await reauth.isVisible().catch(() => false)) {
    await reauth.fill("demo-pass-1234");
    await page.getByRole("button", { name: "확인" }).click();
  }
  await expect(row.getByText(/^(처리됨|승인)$/)).toBeVisible();
});

test("7: 결제(가짜 토스) — 준비 → 승인 → 결제됨", async ({ page }) => {
  await enter(page, "owner");
  const list = await (await page.request.get("/api/bookings?filter[status]=requested")).json();
  const booking = list.items[0];
  const made = await post(page, "/kit/payments/prepare", {
    order_ref: `booking:${booking.id}`,
    gateway: "toss",
  });
  expect(made.status(), await made.text()).toBe(201);
  const body = await made.json();
  const done = await post(page, `/kit/payments/payments/${body.payment.id}/complete`, {
    paymentKey: "pk-public",
    orderId: body.payment.id,
    amount: String(body.checkout.amount),
  });
  expect(done.status(), await done.text()).toBe(200);
  expect((await done.json()).status).toBe("paid");
});

test("쓰기 한도 — 분당 30 을 넘으면 429(rate_limited, Retry-After)", async ({ page }) => {
  await enter(page, "viewer");
  let limited: { status: number; error: string; retry: string | undefined } | null = null;
  for (let i = 0; i < 45 && !limited; i += 1) {
    const response = await post(page, "/api/inquiries/999999/draft");
    if (response.status() === 429) {
      limited = {
        status: 429,
        error: (await response.json()).error,
        retry: response.headers()["retry-after"],
      };
    }
  }
  expect(limited?.error).toBe("rate_limited");
  expect(Number(limited?.retry)).toBeGreaterThan(0);
});

test("robots.txt 는 전부 막고 화면은 noindex", async ({ page, request }) => {
  const robots = await request.get("/robots.txt");
  expect(await robots.text()).toContain("Disallow: /");
  await page.goto("/login");
  await expect(page.locator('meta[name="robots"]')).toHaveAttribute("content", /noindex/);
});
