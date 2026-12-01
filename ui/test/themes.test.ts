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

  it.each(THEME_NAMES)("%s 는 변수 아홉을 모두 정한다", (name) => {
    const css = themeCss(THEMES[name]);
    expect(css.startsWith(`[data-kit-theme="${name}"] {`)).toBe(true);
    for (const token of TOKEN_NAMES) {
      expect(THEMES[name].vars[token]).toMatch(/\S/);
      expect(css).toContain(`${token}: ${THEMES[name].vars[token]};`);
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
