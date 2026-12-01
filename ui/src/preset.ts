/** Tailwind 3.4 프리셋 — 색·모서리·줄 높이를 `--kit-*` 변수에 묶는다. 값은 테마 CSS 가 정한다. */
const line = "color-mix(in srgb, var(--kit-fg) 14%, transparent)";
// 70%: 바탕(`--kit-bg`) 위에서도 WCAG AA 4.5:1(64% 는 t1·t4 바탕에서 4.26).
const muted = "color-mix(in srgb, var(--kit-fg) 70%, var(--kit-surface))";

export const preset = {
  theme: {
    extend: {
      colors: {
        kit: {
          bg: "var(--kit-bg)",
          surface: "var(--kit-surface)",
          fg: "var(--kit-fg)",
          muted,
          line,
          // 상태 배지 바탕 — 글자색 8%(바탕·표면이 같은 흰색인 t2 에서도 회색).
          chip: "color-mix(in srgb, var(--kit-fg) 8%, var(--kit-surface))",
          accent: "var(--kit-accent)",
          "on-accent": "var(--kit-on-accent, var(--kit-surface))",
          "accent-2": "var(--kit-accent-2)",
          "accent-soft": "var(--kit-accent-soft)",
          nav: "var(--kit-nav-bg)",
          "nav-fg": "var(--kit-nav-fg)",
          ok: "var(--kit-ok)",
          warn: "var(--kit-warn)",
          bad: "var(--kit-bad)",
        },
      },
      borderRadius: { kit: "var(--kit-radius)" },
      boxShadow: { kit: "var(--kit-shadow)" },
      height: { "kit-row": "var(--kit-row-h)" },
      minHeight: { "kit-row": "var(--kit-row-h)", touch: "44px" },
      minWidth: { touch: "44px" },
      fontSize: { kit: "var(--kit-font-size)" },
      fontFamily: {
        kit: [
          "Pretendard Variable",
          "Pretendard",
          "-apple-system",
          "BlinkMacSystemFont",
          "system-ui",
          "Apple SD Gothic Neo",
          "Noto Sans KR",
          "sans-serif",
        ],
      },
    },
  },
};

export default preset;
