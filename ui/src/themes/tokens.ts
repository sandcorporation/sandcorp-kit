/** 타입 다섯의 토큰. CSS 변수 이름은 `docs/design.md` M8 「토큰」 그대로. */

export const THEME_NAMES = ["t1-classic", "t2-modern", "t3-dark", "t4-dense", "t5-mobile"] as const;

export type ThemeName = (typeof THEME_NAMES)[number];

export type ShellVariant = "sidebar" | "topnav" | "iconbar" | "tree-tabs" | "bottom-tabs";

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
] as const;

export type TokenName = (typeof TOKEN_NAMES)[number];

export interface Theme {
  readonly name: ThemeName;
  readonly shell: ShellVariant;
  readonly vars: Readonly<Record<TokenName, string>>;
}

export const THEMES: Readonly<Record<ThemeName, Theme>> = {
  "t1-classic": {
    name: "t1-classic",
    shell: "sidebar",
    vars: {
      "--kit-bg": "#f4f6f9",
      "--kit-surface": "#ffffff",
      "--kit-fg": "#1f2937",
      "--kit-accent": "#1d4ed8",
      "--kit-accent-2": "#0369a1",
      "--kit-radius": "6px",
      "--kit-row-h": "44px",
      "--kit-font-size": "14px",
      "--kit-shadow": "0 1px 2px rgb(15 23 42 / 0.08)",
    },
  },
  "t2-modern": {
    name: "t2-modern",
    shell: "topnav",
    vars: {
      "--kit-bg": "#fafaf9",
      "--kit-surface": "#ffffff",
      "--kit-fg": "#18181b",
      "--kit-accent": "#6d28d9",
      "--kit-accent-2": "#be185d",
      "--kit-radius": "12px",
      "--kit-row-h": "48px",
      "--kit-font-size": "14px",
      "--kit-shadow": "0 4px 14px rgb(24 24 27 / 0.08)",
    },
  },
  "t3-dark": {
    name: "t3-dark",
    shell: "iconbar",
    vars: {
      "--kit-bg": "#0f172a",
      "--kit-surface": "#1e293b",
      "--kit-fg": "#e2e8f0",
      "--kit-accent": "#38bdf8",
      "--kit-accent-2": "#c4b5fd",
      "--kit-radius": "8px",
      "--kit-row-h": "40px",
      "--kit-font-size": "14px",
      "--kit-shadow": "0 0 0 1px rgb(148 163 184 / 0.16)",
    },
  },
  "t4-dense": {
    name: "t4-dense",
    shell: "tree-tabs",
    vars: {
      "--kit-bg": "#eef1f5",
      "--kit-surface": "#ffffff",
      "--kit-fg": "#111827",
      "--kit-accent": "#0f766e",
      "--kit-accent-2": "#b45309",
      "--kit-radius": "2px",
      "--kit-row-h": "32px",
      "--kit-font-size": "13px",
      "--kit-shadow": "none",
    },
  },
  "t5-mobile": {
    name: "t5-mobile",
    shell: "bottom-tabs",
    vars: {
      "--kit-bg": "#f4f4f5",
      "--kit-surface": "#ffffff",
      "--kit-fg": "#18181b",
      "--kit-accent": "#15803d",
      "--kit-accent-2": "#c2410c",
      "--kit-radius": "16px",
      "--kit-row-h": "56px",
      "--kit-font-size": "16px",
      "--kit-shadow": "0 2px 8px rgb(24 24 27 / 0.08)",
    },
  },
};

export function isThemeName(value: unknown): value is ThemeName {
  return typeof value === "string" && (THEME_NAMES as readonly string[]).includes(value);
}

/** 테마 변수 블록. `[data-kit-theme="<이름>"]` 아래에 둔다. */
export function themeCss(theme: Theme): string {
  const body = TOKEN_NAMES.map((name) => `  ${name}: ${theme.vars[name]};`).join("\n");
  return `[data-kit-theme="${theme.name}"] {\n${body}\n}\n`;
}
