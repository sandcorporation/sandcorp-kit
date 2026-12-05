import AxeBuilder from "@axe-core/playwright";
import { expect, type Locator, type Page } from "@playwright/test";

export const PASSWORD = "demo-pass-1234";

/**
 * 세션 로그인을 API 로 한다(CSRF 쿠키 → 로그인 POST → 이동). 로그인 화면(페이지 적재·입력·클릭)을 거치지
 * 않아 시험마다 약 0.3초가 준다. 로그인 화면 자체를 보는 시험만 `signInThroughForm` 을 쓴다.
 */
export async function signIn(page: Page, username: string, next = "/"): Promise<void> {
  const csrf = await page.request.get("/kit/auth/csrf/");
  expect(csrf.status(), "CSRF 쿠키").toBe(204);
  const token = (await page.context().cookies()).find((c) => c.name === "csrftoken")?.value;
  expect(token, "csrftoken 쿠키").toBeTruthy();
  const response = await page.request.post("/kit/auth/login/", {
    headers: { "X-CSRFToken": token ?? "" },
    data: { username, password: PASSWORD },
  });
  expect(response.status(), `로그인 POST ${response.status()} (${username})`).toBe(200);
  await page.goto(next);
  await expect(page.getByRole("navigation", { name: "주 메뉴" })).toBeVisible();
}

/** 로그인 화면으로 로그인한다 — 화면의 `next` 처리·입력·오류 표시를 보는 시험용. */
export async function signInThroughForm(page: Page, username: string, next = "/"): Promise<void> {
  await page.goto(`/login?next=${encodeURIComponent(next)}`);
  await page.getByLabel("아이디").fill(username);
  await page.getByLabel("비밀번호").fill(PASSWORD);
  // 로그인 POST 가 응답 없이 멈추는 간헐 실패를 잡으려고 응답·시간을 따로 본다.
  // clock-allow — 실패 메시지에 싣는 걸린 시간
  const started = Date.now();
  const answered = page.waitForResponse(
    (r) => r.url().endsWith("/kit/auth/login/") && r.request().method() === "POST",
    { timeout: 2_000 }, // 시험 한도(3초)보다 먼저 끝나 아래 메시지가 남게
  );
  await page.getByRole("button", { name: "로그인" }).click();
  const response = await answered.catch((error: unknown) => {
    // clock-allow — 실패 메시지에 싣는 걸린 시간
    throw new Error(`로그인 POST 응답 없음(${Date.now() - started}ms, ${username}): ${error}`);
  });
  // clock-allow — 실패 메시지에 싣는 걸린 시간
  expect(response.status(), `로그인 POST ${response.status()} (${Date.now() - started}ms)`).toBe(
    200,
  );
  await expect(page.getByRole("navigation", { name: "주 메뉴" })).toBeVisible();
}

/** 문서 전체와 가로 스크롤 상자 어디에도 넘침이 없다(M8 판정 ③). */
export async function expectNoHorizontalOverflow(page: Page): Promise<void> {
  const overflow = await page.evaluate(() => {
    const root = document.documentElement;
    const out: string[] = [];
    if (root.scrollWidth > root.clientWidth)
      out.push(`document ${root.scrollWidth}>${root.clientWidth}`);
    // 가로 스크롤 상자 안에 숨은 넘침(표가 밀려 열이 화면 밖)도 넘침이다.
    for (const el of Array.from(document.querySelectorAll<HTMLElement>("main *"))) {
      const x = getComputedStyle(el).overflowX;
      if ((x === "auto" || x === "scroll") && el.scrollWidth > el.clientWidth + 1)
        out.push(`${el.tagName.toLowerCase()}.${el.className} ${el.scrollWidth}>${el.clientWidth}`);
    }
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

/** 프로젝트 이름에서 타입 이름(`visual-t1-classic` → `t1-classic`). */
export const themeOf = (projectName: string): string => projectName.replace(/^visual-/, "");

/** 필수 요소가 모두 보이고 뷰포트 가로 안이며(M8 ②), 서로 겹치지 않는다(④). */
export async function expectLaidOut(page: Page, required: readonly Locator[]): Promise<void> {
  const viewport = page.viewportSize();
  const boxes: { name: string; x: number; y: number; w: number; h: number }[] = [];
  for (const locator of required) {
    await expect(locator).toBeVisible();
    const box = await locator.boundingBox();
    expect(box).not.toBeNull();
    if (!box || !viewport) continue;
    expect(box.x).toBeGreaterThanOrEqual(0);
    expect(box.x + box.width).toBeLessThanOrEqual(viewport.width + 0.5);
    expect(box.y).toBeLessThan(viewport.height);
    boxes.push({ name: String(locator), x: box.x, y: box.y, w: box.width, h: box.height });
  }
  const overlaps: string[] = [];
  boxes.forEach((a, i) => {
    for (const b of boxes.slice(i + 1)) {
      const dx = Math.min(a.x + a.w, b.x + b.w) - Math.max(a.x, b.x);
      const dy = Math.min(a.y + a.h, b.y + b.h) - Math.max(a.y, b.y);
      const inside = (p: typeof a, q: typeof a) =>
        p.x >= q.x - 0.5 &&
        p.y >= q.y - 0.5 &&
        p.x + p.w <= q.x + q.w + 0.5 &&
        p.y + p.h <= q.y + q.h + 0.5;
      // 감싸는 요소 안의 요소(카드 안 스위치)는 겹침이 아니다.
      if (dx > 0.5 && dy > 0.5 && !inside(a, b) && !inside(b, a))
        overlaps.push(`${a.name} × ${b.name}`);
    }
  });
  expect(overlaps).toEqual([]);
}

/**
 * 접근성 심각(serious·critical) 위반 0(M8 ⑤).
 *
 * 단일 프레임 모드(`setLegacyMode`)로 돈다 — 기본 모드는 프레임마다 `runPartial` 뒤 빈 페이지를 하나 더
 * 열어 axe 를 다시 주입하고 `finishRun` 한다(화면당 약 0.2초 더). 데모 화면에는 iframe 이 없어 결과가 같다
 * (화면 6 × 타입 3 에서 위반·통과·미확정 목록 일치 확인, #151).
 */
export async function expectNoSeriousA11y(page: Page): Promise<void> {
  // 화면 이동 직후엔 Next 가 머리말(제목)을 본문보다 늦게 바꾼다 — 제목이 찰 때까지 기다린 뒤 잰다.
  await expect(page).toHaveTitle(/.+/);
  const result = await new AxeBuilder({ page }).setLegacyMode().analyze();
  const serious = result.violations
    .filter((v) => v.impact === "serious" || v.impact === "critical")
    .flatMap((v) =>
      v.nodes.map((n) => `${v.id}: ${n.target.join(" ")} — ${n.any[0]?.message ?? ""}`),
    );
  expect(serious).toEqual([]);
}
