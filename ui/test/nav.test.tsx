import { render, screen } from "@testing-library/react";
import type { ReactNode } from "react";
import { describe, expect, it } from "vitest";
import { latestGate, sameOriginPath, TaskList } from "../src/index.js";

const ORIGIN = "https://app.example";

describe("sameOriginPath — 바깥 이동 대상은 같은 출처의 길만", () => {
  it.each([
    ["/\\evil.com", "/"],
    ["/\\\\evil.com", "/"],
    ["/\t/evil.com", "/"],
    ["/\n/evil.com", "/"],
    ["/\r\n/evil.com/x", "/"],
    ["//evil.com", "/"],
    ["https://evil.com", "/"],
    [`${ORIGIN}/ok`, "/"],
    ["javascript:alert(1)", "/"],
    ["evil.com", "/"],
    ["", "/"],
    [null, "/"],
  ])("%j → 기본 경로", (raw, want) => {
    expect(sameOriginPath(raw, "/", ORIGIN)).toBe(want);
  });

  it.each([
    ["/ok", "/ok"],
    ["/bookings?status=requested#top", "/bookings?status=requested#top"],
    ["/a/../b", "/b"],
    ["/%2F%2Fevil.com", "/%2F%2Fevil.com"],
  ])("%j → 그 길", (raw, want) => {
    expect(sameOriginPath(raw, "/", ORIGIN)).toBe(want);
  });

  it("기본 경로를 바꿀 수 있다", () => {
    expect(sameOriginPath("//evil.com", "", ORIGIN)).toBe("");
  });
});

describe("latestGate — 마지막 요청의 응답만", () => {
  it("뒤에 시작한 요청이 있으면 앞 요청은 옛 것", () => {
    const begin = latestGate();
    const first = begin();
    const second = begin();
    expect(first()).toBe(false);
    expect(second()).toBe(true);
    begin(); // 조건만 바꿔도 진행 중인 요청은 옛 것
    expect(second()).toBe(false);
  });

  it("늦게 온 앞 응답이 뒤 응답을 덮지 않는다", async () => {
    const begin = latestGate();
    let shown = "";
    const load = async (value: string, wait: Promise<void>) => {
      const current = begin();
      await wait;
      if (current()) shown = value;
    };
    let releaseSlow: () => void = () => {};
    const slow = new Promise<void>((resolve) => {
      releaseSlow = resolve;
    });
    const a = load("앞", slow);
    await load("뒤", Promise.resolve());
    releaseSlow();
    await a;
    expect(shown).toBe("뒤");
  });
});

function Link({ href, children }: { href: string; children: ReactNode }) {
  return <a href={href}>{children}</a>;
}

describe("TaskList — 서버가 준 링크", () => {
  it("다른 출처 링크는 잇지 않는다", () => {
    render(
      <TaskList
        title="할 일"
        link={Link}
        items={[
          { key: "ok", label: "확정 대기", href: "/bookings?status=requested" },
          { key: "evil", label: "바깥", href: "/\\evil.com" },
          { key: "abs", label: "절대", href: "https://evil.com" },
        ]}
      />,
    );
    const links = screen.getAllByRole("link", { name: "보기" });
    expect(links.map((a) => a.getAttribute("href"))).toEqual(["/bookings?status=requested"]);
  });
});
