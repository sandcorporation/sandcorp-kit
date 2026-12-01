/** 상태 배지 — 회색 바탕 + 점 하나(시안 BRIEF 「색 절제」). 글자는 서버 값 또는 주입한 이름. */

export type Tone = "ok" | "warn" | "bad" | "none";

const DOT: Record<Tone, string> = {
  ok: "bg-kit-ok",
  warn: "bg-kit-warn",
  bad: "bg-kit-bad",
  none: "bg-kit-muted",
};

export function StatusBadge({ label, tone = "none" }: { label: string; tone?: Tone }) {
  return (
    <span
      data-tone={tone}
      className="inline-flex items-center gap-1.5 rounded-kit bg-kit-chip px-2 py-0.5 text-xs text-kit-fg"
    >
      <span aria-hidden="true" className={`h-1.5 w-1.5 rounded-full ${DOT[tone]}`} />
      {label}
    </span>
  );
}

export function AiBadge({ label = "AI 초안" }: { label?: string }) {
  return (
    <span className="inline-flex items-center rounded-kit border border-kit-accent bg-kit-surface px-1.5 py-0.5 text-xs text-kit-accent">
      {label}
    </span>
  );
}
