// @vitest-environment node
import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";
import { THEME_NAMES, THEMES, TOKEN_NAMES, themeCss } from "../src/themes/tokens.js";

describe("테마 다섯", () => {
  it("다섯 타입이 뼈대를 하나씩 가진다", () => {
    expect(THEME_NAMES.map((t) => THEMES[t].shell)).toEqual([
      "sidebar",
      "topnav",
      "iconbar",
      "tree-tabs",
      "bottom-tabs",
    ]);
  });

  it.each(THEME_NAMES)("%s 는 변수를 모두 정한다", (name) => {
    const css = themeCss(THEMES[name]);
    expect(css.startsWith(`[data-kit-theme="${name}"] {`)).toBe(true);
    for (const token of TOKEN_NAMES) {
      expect(THEMES[name].vars[token]).toMatch(/\S/);
      expect(css).toContain(`${token}: ${THEMES[name].vars[token]};`);
    }
  });

  it("어두운 타입은 기본 위젯도 어둡게(color-scheme), 포인트 위 글자는 AA 이상", () => {
    const lum = (hex: string) => {
      const [r, g, b] = [1, 3, 5].map((i) => {
        const c = Number.parseInt(hex.slice(i, i + 2), 16) / 255;
        return c <= 0.03928 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4;
      }) as [number, number, number];
      return 0.2126 * r + 0.7152 * g + 0.0722 * b;
    };
    const ratio = (a: string, b: string) => {
      const [x, y] = [lum(a), lum(b)].sort((p, q) => q - p) as [number, number];
      return (x + 0.05) / (y + 0.05);
    };
    for (const name of THEME_NAMES) {
      const theme = THEMES[name];
      const css = themeCss(theme);
      expect(css).toContain(`color-scheme: ${name === "t3-dark" ? "dark" : "light"};`);
      expect(css).toContain(`--kit-on-accent: ${theme.onAccent};`);
      expect(ratio(theme.vars["--kit-accent"], theme.onAccent)).toBeGreaterThanOrEqual(4.5);
    }
  });

  it("포인트·바탕·둥글기는 시안 BRIEF(색 절제) 값이다", () => {
    const brief: Record<string, [string, string, string]> = {
      "t1-classic": ["#f5f7fa", "#2f5d9e", "6px"],
      "t2-minimal": ["#ffffff", "#2f6f5e", "12px"],
      "t3-dark": ["#111418", "#6b8fb3", "10px"],
      "t4-dense": ["#eef1f4", "#2e6b66", "2px"],
      "t5-mobile": ["#f8fafc", "#b4532a", "16px"],
    };
    for (const t of THEME_NAMES) {
      const v = THEMES[t].vars;
      expect([v["--kit-bg"], v["--kit-accent"], v["--kit-radius"]]).toEqual(brief[t]);
    }
    expect(THEMES["t4-dense"].vars["--kit-row-h"]).toBe("32px");
    expect(THEMES["t4-dense"].vars["--kit-font-size"]).toBe("13px");
  });

  it("둘째 포인트 색이 없다 — accent-2 는 채도 낮은 회색", () => {
    for (const t of THEME_NAMES) {
      const hex = THEMES[t].vars["--kit-accent-2"];
      const ch = [1, 3, 5].map((i) => Number.parseInt(hex.slice(i, i + 2), 16));
      expect(Math.max(...ch) - Math.min(...ch)).toBeLessThan(48);
    }
  });

  it("t5 는 터치 크기를 지킨다", () => {
    expect(Number.parseInt(THEMES["t5-mobile"].vars["--kit-row-h"], 10)).toBeGreaterThanOrEqual(44);
  });

  it("값에 CSS 를 끊는 글자가 없다", () => {
    const all = THEME_NAMES.flatMap((t) => Object.values(THEMES[t].vars)).join("");
    expect(all).not.toMatch(/[;{}<>]/);
  });

  it("subpath 내보내기가 테마마다 있다", () => {
    const pkg = JSON.parse(readFileSync(new URL("../package.json", import.meta.url), "utf8"));
    expect(Object.keys(pkg.exports)).toContain("./themes/*");
    for (const t of THEME_NAMES) {
      expect(() => readFileSync(new URL(`../src/themes/${t}.ts`, import.meta.url))).not.toThrow();
    }
  });
});
