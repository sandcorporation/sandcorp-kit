import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { AppShell, type LinkProps } from "../src/index.js";
import { SAMPLE_MENU, SAMPLE_SCOPES } from "../src/shell/fixtures.js";
import { THEME_NAMES, THEMES, type ThemeName } from "../src/themes/tokens.js";

afterEach(cleanup);

function shell(theme: ThemeName, extra: Partial<Parameters<typeof AppShell>[0]> = {}) {
  return render(
    <AppShell
      theme={theme}
      brand="한빛수학학원"
      title="대시보드"
      menu={SAMPLE_MENU}
      scopes={SAMPLE_SCOPES}
      currentPath="/bookings"
      {...extra}
    >
      <p>본문</p>
    </AppShell>,
  );
}

describe("AppShell 아이콘·머리줄(V5·V7)", () => {
  it.each(["t3-dark", "t5-mobile"] as const)(
    "%s 메뉴 아이콘은 선 SVG — 글자 한 자가 아니다",
    (theme) => {
      const { container } = shell(theme);
      const nav = container.querySelector("nav") as HTMLElement;
      const icons = nav.querySelectorAll("svg[data-icon]");
      expect(icons.length).toBeGreaterThan(0);
      for (const link of nav.querySelectorAll("a")) {
        expect(link.querySelector("svg")).not.toBeNull();
        for (const span of link.querySelectorAll("span[aria-hidden]")) {
          expect([...(span.textContent ?? "")].length).not.toBe(1);
        }
      }
    },
  );

  it("t2 위 메뉴 알약은 머리줄보다 낮고(h-9) 위아래 여백을 둔다", () => {
    shell("t2-minimal");
    const active = screen.getByRole("link", { current: "page" });
    expect(active.className).toContain("h-9");
    expect(active.className).not.toContain("min-h-kit-row");
    expect(active.closest("nav")?.className).toContain("py-2");
  });

  it.each(THEME_NAMES.filter((t) => t !== "t5-mobile"))(
    "%s 선택 메뉴 글자는 포인트 위 글자색",
    (theme) => {
      shell(theme);
      const active = screen.getAllByRole("link", { current: "page" })[0] as HTMLElement;
      expect(active.className).toContain("text-kit-on-accent");
    },
  );
});

describe("AppShell", () => {
  it.each(THEME_NAMES)("%s: 테마 뼈대·주 메뉴·본문", (theme) => {
    const { container } = shell(theme);
    const root = container.firstElementChild as HTMLElement;
    expect(root.dataset.kitTheme).toBe(theme);
    expect(root.dataset.kitShell).toBe(THEMES[theme].shell);
    expect(screen.getByRole("navigation", { name: "주 메뉴" })).toBeTruthy();
    expect(screen.getByRole("main").textContent).toContain("본문");
  });

  it.each(THEME_NAMES)("%s: 서버가 주지 않은 스코프의 메뉴는 없다", (theme) => {
    shell(theme);
    const nav = screen.getByRole("navigation", { name: "주 메뉴" });
    expect(within(nav).queryByRole("link", { name: /역할/ })).toBeNull();
    expect(within(nav).getAllByRole("link", { name: /예약 목록|예/ }).length).toBeGreaterThan(0);
  });

  it("스코프가 비면 스코프 없는 메뉴만", () => {
    shell("t1-classic", { scopes: [] });
    const links = within(screen.getByRole("navigation")).getAllByRole("link");
    expect(links.map((a) => a.textContent)).toEqual(["대시보드"]);
  });

  it("지금 화면에 aria-current", () => {
    shell("t1-classic");
    const current = screen.getByRole("link", { current: "page" });
    expect(current.textContent).toBe("예약 목록");
  });

  it("라우터 주입", () => {
    const Link = ({ href, children, ...rest }: LinkProps) => (
      <a href={href} data-router="x" {...rest}>
        {children}
      </a>
    );
    shell("t2-minimal", { link: Link });
    for (const a of screen.getAllByRole("link")) expect(a.dataset.router).toBe("x");
  });

  it("t4: Alt+숫자 단축키 표시와 이동", () => {
    const onNavigate = vi.fn();
    shell("t4-dense", { onNavigate });
    expect(screen.getAllByText(/^Alt\+\d$/).length).toBeGreaterThan(0);
    fireEvent.keyDown(window, { key: "2", altKey: true });
    expect(onNavigate).toHaveBeenCalledWith("/bookings");
    fireEvent.keyDown(window, { key: "2" });
    expect(onNavigate).toHaveBeenCalledTimes(1);
  });

  it("t4: 하위 탭", () => {
    shell("t4-dense");
    const tabs = screen.getByRole("navigation", { name: "하위 메뉴" });
    expect(
      within(tabs)
        .getAllByRole("link")
        .map((a) => a.textContent),
    ).toEqual(["예약 목록", "수강생"]);
  });

  it("t5: 아래 탭은 터치 크기", () => {
    shell("t5-mobile");
    for (const a of within(screen.getByRole("navigation")).getAllByRole("link")) {
      expect(a.className).toContain("min-h-touch");
      expect(a.className).toContain("min-w-touch");
    }
  });

  it("t3: 아이콘 막대도 이름을 읽어 준다", () => {
    shell("t3-dark");
    expect(screen.getByRole("link", { name: "자동화" })).toBeTruthy();
  });

  it("문자열 주입", () => {
    shell("t1-classic", { strings: { nav: "Main" } });
    expect(screen.getByRole("navigation", { name: "Main" })).toBeTruthy();
  });

  it("서버 값은 글자로 그린다", () => {
    const evil = '<img src=x onerror="alert(1)">';
    const { container } = shell("t1-classic", {
      brand: evil,
      title: evil,
      menu: [{ key: "x", label: evil, href: "/x" }],
    });
    expect(container.querySelector("img")).toBeNull();
    expect(screen.getAllByText(evil).length).toBeGreaterThan(0);
  });
});

describe("AppShell 표시 규칙(V6b·c)", () => {
  it.each(THEME_NAMES)("%s 뿌리는 낱말 단위로 꺾는다(keep-all)", (theme) => {
    const { container } = shell(theme);
    const root = container.querySelector(".kit-root") as HTMLElement;
    expect(root.className).toContain("break-keep");
    expect(root.className).toContain("break-words");
  });

  it("아래 탭바 높이 + safe-area 만큼 본문 아래 여백", () => {
    const { container } = shell("t5-mobile");
    const main = container.querySelector("main") as HTMLElement;
    expect(main.className).toContain("pb-[calc(4rem+env(safe-area-inset-bottom)+1rem)]");
    const nav = screen.getByRole("navigation", { name: "주 메뉴" });
    expect(nav.querySelector("ul")?.className).toContain("h-16");
  });
});
