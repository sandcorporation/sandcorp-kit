import { afterEach, describe, expect, it, vi } from "vitest";
import { createKitClient, KitApiError, listSearch } from "../src/client/client.js";

type Call = { url: string; init: RequestInit };

function fake(responses: Response[]) {
  const calls: Call[] = [];
  const fn = vi.fn(async (url: string | URL | Request, init?: RequestInit) => {
    calls.push({ url: String(url), init: init ?? {} });
    const next = responses.shift();
    if (!next) throw new Error("응답 없음");
    return next;
  });
  return { fetcher: fn as unknown as typeof fetch, calls };
}

const ok = (body: unknown, init: ResponseInit = {}) =>
  new Response(JSON.stringify(body), {
    status: 200,
    headers: { "Content-Type": "application/json" },
    ...init,
  });

function headers(call: Call | undefined): Record<string, string> {
  return (call?.init.headers ?? {}) as Record<string, string>;
}

afterEach(() => {
  // biome-ignore lint/suspicious/noDocumentCookie: 시험에서 쿠키를 비운다
  document.cookie = "csrftoken=; expires=Thu, 01 Jan 1970 00:00:00 GMT";
});

describe("listSearch", () => {
  it("core.yaml 목록 인자로 바꾼다", () => {
    expect(
      listSearch({
        q: "김",
        filter: { status__in: ["requested", "confirmed"], course: "3", memo: "" },
        sort: "-starts_at",
        page: 2,
      }),
    ).toBe(
      "?q=%EA%B9%80&filter%5Bstatus__in%5D=requested%2Cconfirmed&filter%5Bcourse%5D=3&sort=-starts_at&page=2",
    );
    expect(listSearch({})).toBe("");
  });
});

describe("createKitClient — 세션", () => {
  it("읽기는 CSRF 없이, X-Tenant 를 싣고 같은 출처 쿠키로", async () => {
    const { fetcher, calls } = fake([ok({ items: [], total: 0, page: 1, page_size: 50 })]);
    const client = createKitClient("", { kind: "session", tenant: "hanbit" }, fetcher);
    await client.list("/api/bookings", { q: "a" });
    expect(calls[0]?.url).toBe("/api/bookings?q=a");
    expect(headers(calls[0])["X-Tenant"]).toBe("hanbit");
    expect(headers(calls[0])["X-CSRFToken"]).toBeUndefined();
    expect(calls[0]?.init.credentials).toBe("same-origin");
  });

  it("쓰기는 쿠키가 없으면 csrf 를 먼저 받아 X-CSRFToken 으로 보낸다", async () => {
    const { fetcher, calls } = fake([new Response(null, { status: 204 }), ok({ id: 1 })]);
    const wrapped = (async (url: string, init?: RequestInit) => {
      const res = await (fetcher as (u: string, i?: RequestInit) => Promise<Response>)(url, init);
      // biome-ignore lint/suspicious/noDocumentCookie: 서버가 내준 쿠키 흉내
      if (url.endsWith("/kit/auth/csrf/")) document.cookie = "csrftoken=tok%20en";
      return res;
    }) as unknown as typeof fetch;
    const client = createKitClient("/", { kind: "session" }, wrapped);
    await client.patch("/api/bookings/1", { memo: "x" });
    expect(calls.map((c) => c.url)).toEqual(["/kit/auth/csrf/", "/api/bookings/1"]);
    expect(headers(calls[1])["X-CSRFToken"]).toBe("tok en");
    expect(calls[1]?.init.method).toBe("PATCH");
    expect(calls[1]?.init.body).toBe('{"memo":"x"}');
  });

  it("오류 형식을 KitApiError 로", async () => {
    const body = {
      error: "insufficient_scope",
      message: "booking.confirm 스코프가 없다",
      fields: {},
    };
    const { fetcher } = fake([ok(body, { status: 403 })]);
    const client = createKitClient("", { kind: "session" }, fetcher);
    const err = await client.get("/api/bookings/1").catch((e: unknown) => e);
    expect(err).toBeInstanceOf(KitApiError);
    expect(err).toMatchObject({ status: 403, error: "insufficient_scope", message: body.message });
  });

  it("오류 형식이 아닌 응답도 KitApiError(http_error)", async () => {
    const { fetcher } = fake([new Response("<html>", { status: 502 })]);
    const err = await createKitClient("", { kind: "session" }, fetcher)
      .me()
      .catch((e: unknown) => e);
    expect(err).toMatchObject({ status: 502, error: "http_error", fields: {} });
  });
});

describe("createKitClient — 토큰", () => {
  it("Authorization 을 싣고 쿠키·CSRF 는 쓰지 않는다", async () => {
    // biome-ignore lint/suspicious/noDocumentCookie: 쿠키가 있어도 싣지 않는지 본다
    // biome-ignore lint/suspicious/noDocumentCookie: 시험에서 쿠키를 둔다
    document.cookie = "csrftoken=abc";
    const { fetcher, calls } = fake([ok({ id: 1 })]);
    await createKitClient("https://kit.example", { kind: "bearer", token: "t" }, fetcher).post(
      "/api/x",
      {},
    );
    expect(calls[0]?.url).toBe("https://kit.example/api/x");
    expect(headers(calls[0]).Authorization).toBe("Bearer t");
    expect(headers(calls[0])["X-CSRFToken"]).toBeUndefined();
    expect(calls[0]?.init.credentials).toBe("omit");
  });
});

describe("이력·내려받기", () => {
  it("timeline 은 /kit/audit/<type>/<id>/ 의 items", async () => {
    const item = {
      at: "2026-12-01T00:00:00.000000Z",
      actor: { sub: "1", kind: "user", display: "a" },
      via: "web",
      action: "x",
      changes: {},
      ai_draft: null,
    };
    const { fetcher, calls } = fake([ok({ items: [item] })]);
    const items = await createKitClient("", { kind: "session" }, fetcher).timeline("booking", 7);
    expect(calls[0]?.url).toBe("/kit/audit/booking/7/");
    expect(items).toEqual([item]);
  });

  it("download 은 쪽 인자를 빼고 형식을 더한다, 파일 이름은 Content-Disposition", async () => {
    const res = new Response("a,b", {
      headers: { "Content-Disposition": "attachment; filename*=UTF-8''%EC%98%88%EC%95%BD.csv" },
    });
    const { fetcher, calls } = fake([res]);
    const got = await createKitClient("", { kind: "session" }, fetcher).download(
      "/api/bookings/export",
      { q: "김", page: 3, page_size: 20, sort: "status" },
      { format: "csv" },
    );
    expect(calls[0]?.url).toBe("/api/bookings/export?q=%EA%B9%80&sort=status&format=csv");
    expect(got.filename).toBe("예약.csv");
    expect(got.blob.size).toBe(3);
  });
});

describe("createKitClient — 로그아웃", () => {
  it("제공자 로그아웃 주소(200)는 돌려주고 204 는 null", async () => {
    const url = "https://idp.example.test/logout?client_id=a";
    const { fetcher } = fake([ok({ end_session_url: url }), new Response(null, { status: 204 })]);
    const client = createKitClient("", { kind: "session" }, fetcher);
    // biome-ignore lint/suspicious/noDocumentCookie: 시험에서 쿠키를 둔다
    document.cookie = "csrftoken=abc";
    expect(await client.logout()).toBe(url);
    expect(await client.logout()).toBeNull();
  });
});
