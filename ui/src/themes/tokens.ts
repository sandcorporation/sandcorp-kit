/** 타입 다섯의 토큰. CSS 변수 이름은 spec/modules/ui.md 「토큰」. */

export const THEME_NAMES = [
  "t1-classic",
  "t2-minimal",
  "t3-dark",
  "t4-dense",
  "t5-mobile",
] as const;

export type ThemeName = (typeof THEME_NAMES)[number];

export type ShellVariant = "sidebar" | "topnav" | "iconbar" | "tree-tabs" | "bottom-tabs";

/** 명세 M8 이 정한 아홉 변수 + 시안(BRIEF)에서 더한 여섯(`--kit-accent-soft`·`--kit-nav-*`·상태 점 셋). */
export const TOKEN_NAMES = [
  "--kit-bg",
  "--kit-surface",
  "--kit-fg",
  "--kit-accent",
  "--kit-accent-2",
  "--kit-radius",
  "--kit-row-h",
  "--kit-font-size",
  "--kit-shadow",
  "--kit-accent-soft",
  "--kit-nav-bg",
  "--kit-nav-fg",
  "--kit-ok",
  "--kit-warn",
  "--kit-bad",
] as const;

export type TokenName = (typeof TOKEN_NAMES)[number];

export interface Theme {
  readonly name: ThemeName;
  readonly shell: ShellVariant;
  /** 브라우저 기본 위젯(체크박스·날짜 칸·스크롤바)의 밝기. */
  readonly scheme: "light" | "dark";
  /** 포인트 색 바탕 위 글자(`--kit-on-accent`). 밝은 타입은 표면색, 어두운 타입은 더 짙은 색. */
  readonly onAccent: string;
  readonly vars: Readonly<Record<TokenName, string>>;
}

/**
 * 값은 시안 BRIEF 표에 「색 절제」 값을 덮은 것. 포인트 색은 타입마다 하나이고
 * `--kit-accent-2` 는 둘째 포인트가 아니라 보조 글자(회색)다.
 */
export const THEMES: Readonly<Record<ThemeName, Theme>> = {
  "t1-classic": {
    name: "t1-classic",
    scheme: "light",
    onAccent: "#ffffff",
    shell: "sidebar",
    vars: {
      "--kit-bg": "#f5f7fa",
      "--kit-surface": "#ffffff",
      "--kit-fg": "#1f2937",
      "--kit-accent": "#2f5d9e",
      "--kit-accent-2": "#6b7280",
      "--kit-radius": "6px",
      "--kit-row-h": "44px",
      "--kit-font-size": "14px",
      "--kit-shadow": "0 1px 2px rgb(16 24 40 / 0.06)",
      "--kit-accent-soft": "#eef1f5",
      "--kit-nav-bg": "#1e232b",
      "--kit-nav-fg": "#cbd5e1",
      "--kit-ok": "#4f7a5a",
      "--kit-warn": "#a0702e",
      "--kit-bad": "#a54a44",
    },
  },
  "t2-minimal": {
    name: "t2-minimal",
    scheme: "light",
    onAccent: "#ffffff",
    shell: "topnav",
    vars: {
      "--kit-bg": "#ffffff",
      "--kit-surface": "#ffffff",
      "--kit-fg": "#111111",
      "--kit-accent": "#2f6f5e",
      "--kit-accent-2": "#8a8f98",
      "--kit-radius": "12px",
      "--kit-row-h": "52px",
      "--kit-font-size": "14px",
      "--kit-shadow": "none",
      "--kit-accent-soft": "#f0f3f2",
      "--kit-nav-bg": "#ffffff",
      "--kit-nav-fg": "#6b7079",
      "--kit-ok": "#4f7a5a",
      "--kit-warn": "#a0702e",
      "--kit-bad": "#a54a44",
    },
  },
  "t3-dark": {
    name: "t3-dark",
    scheme: "dark",
    onAccent: "#0b0d10",
    shell: "iconbar",
    vars: {
      "--kit-bg": "#111418",
      "--kit-surface": "#1a1e24",
      "--kit-fg": "#e4e6e9",
      "--kit-accent": "#6b8fb3",
      "--kit-accent-2": "#a3a9b1",
      "--kit-radius": "10px",
      "--kit-row-h": "40px",
      "--kit-font-size": "13px",
      "--kit-shadow": "0 0 0 1px #2a3038",
      "--kit-accent-soft": "#20252c",
      "--kit-nav-bg": "#1a1e24",
      "--kit-nav-fg": "#8a9099",
      "--kit-ok": "#7fa38a",
      "--kit-warn": "#c2a06a",
      "--kit-bad": "#c27c76",
    },
  },
  "t4-dense": {
    name: "t4-dense",
    scheme: "light",
    onAccent: "#ffffff",
    shell: "tree-tabs",
    vars: {
      "--kit-bg": "#eef1f4",
      "--kit-surface": "#ffffff",
      "--kit-fg": "#1e2329",
      "--kit-accent": "#2e6b66",
      "--kit-accent-2": "#66707a",
      "--kit-radius": "2px",
      "--kit-row-h": "32px",
      "--kit-font-size": "13px",
      "--kit-shadow": "none",
      "--kit-accent-soft": "#eef1f1",
      "--kit-nav-bg": "#ffffff",
      "--kit-nav-fg": "#66707a",
      "--kit-ok": "#4f7a5a",
      "--kit-warn": "#a0702e",
      "--kit-bad": "#a54a44",
    },
  },
  "t5-mobile": {
    name: "t5-mobile",
    scheme: "light",
    onAccent: "#ffffff",
    shell: "bottom-tabs",
    vars: {
      "--kit-bg": "#f8fafc",
      "--kit-surface": "#ffffff",
      "--kit-fg": "#1e2126",
      "--kit-accent": "#b4532a",
      "--kit-accent-2": "#64748b",
      "--kit-radius": "16px",
      "--kit-row-h": "56px",
      "--kit-font-size": "16px",
      "--kit-shadow": "0 1px 2px rgb(15 23 42 / 0.06)",
      "--kit-accent-soft": "#f5f1ee",
      "--kit-nav-bg": "#ffffff",
      "--kit-nav-fg": "#64748b",
      "--kit-ok": "#4f7a5a",
      "--kit-warn": "#a0702e",
      "--kit-bad": "#a54a44",
    },
  },
};

export function isThemeName(value: unknown): value is ThemeName {
  return typeof value === "string" && (THEME_NAMES as readonly string[]).includes(value);
}

/** 테마 변수 블록. `[data-kit-theme="<이름>"]` 아래에 둔다. */
export function themeCss(theme: Theme): string {
  const body = TOKEN_NAMES.map((name) => `  ${name}: ${theme.vars[name]};`).join("\n");
  return `[data-kit-theme="${theme.name}"] {\n  color-scheme: ${theme.scheme};\n  --kit-on-accent: ${theme.onAccent};\n${body}\n}\n`;
}
