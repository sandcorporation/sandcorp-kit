import type { TimelineItem } from "../client/client.js";
import { AiBadge } from "../data/StatusBadge.js";

export interface TimelineStrings {
  readonly empty: string;
  readonly label: string;
  /** `booking.updated` 같은 동작 → 이름. 없으면 서버 `action_label`, 그다음 동작 그대로. */
  readonly actions: Readonly<Record<string, string>>;
  /** 필드 이름 → 이름. 없으면 서버 `labels`, 그다음 필드 그대로. */
  readonly fields: Readonly<Record<string, string>>;
  readonly via: Readonly<Record<TimelineItem["via"], string>>;
  readonly aiDraft: string;
}

export const DEFAULT_TIMELINE_STRINGS: TimelineStrings = {
  empty: "이력이 없습니다",
  label: "처리 이력",
  actions: {},
  fields: {},
  via: { web: "웹", api: "API", mcp: "MCP", ai: "AI", job: "자동 작업", import: "가져오기" },
  aiDraft: "AI 초안",
};

/** 행위자·경로 한 줄 — 빈 값은 빼고, 같은 글자(`AI` · `AI`)는 한 번만. */
export function actorLine(display: string, via: string): string {
  return [...new Set([display.trim(), via].filter((part) => part !== ""))].join(" · ");
}

const ISO_AT = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}/;

/** 값 → 글자. 빈 값은 null, ISO 시각은 지역 시각 `MM. DD. HH:mm`. */
export function showValue(value: unknown, timeZone = "Asia/Seoul"): string | null {
  if (value === null || value === undefined || value === "") return null;
  if (typeof value === "string" && ISO_AT.test(value)) return formatShortAt(value, timeZone);
  return typeof value === "object" ? JSON.stringify(value) : String(value);
}

/** 변경 줄 — 표시값(`shown`)이 있으면 그것, 빈 값 → 빈 값 줄은 뺀다. */
export function changeRows(
  item: TimelineItem,
  fields: Readonly<Record<string, string>>,
  timeZone?: string,
): { field: string; label: string; before: string; after: string }[] {
  return Object.entries(item.changes).flatMap(([field, pair]) => {
    const [b, a] = item.shown?.[field] ?? pair;
    const before = showValue(b, timeZone);
    const after = showValue(a, timeZone);
    if (before === null && after === null) return [];
    const label = fields[field] ?? item.labels?.[field] ?? field;
    return [{ field, label, before: before ?? "—", after: after ?? "—" }];
  });
}

function parts(at: string, timeZone: string): ((type: string) => string) | null {
  const date = new Date(at);
  if (Number.isNaN(date.getTime())) return null;
  const found = new Intl.DateTimeFormat("en-CA", {
    timeZone,
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    hourCycle: "h23",
  }).formatToParts(date);
  return (type) => found.find((x) => x.type === type)?.value ?? "";
}

/** 지역 시각 `MM. DD. HH:mm`(로캘과 무관하게 같은 꼴). */
export function formatShortAt(at: string, timeZone = "Asia/Seoul"): string {
  const p = parts(at, timeZone);
  return p ? `${p("month")}. ${p("day")}. ${p("hour")}:${p("minute")}` : at;
}

/** `YYYY-MM-DDTHH:MM:SS.ffffffZ` → 지정 시간대의 `YYYY-MM-DD HH:MM`. */
export function formatAt(at: string, timeZone = "Asia/Seoul"): string {
  const p = parts(at, timeZone);
  return p ? `${p("year")}-${p("month")}-${p("day")} ${p("hour")}:${p("minute")}` : at;
}

/** M4 이력(audit.yaml `Timeline`). 서버가 뺀 필드는 그리지 않는다 — 받은 `changes` 만. */
export function Timeline({
  items,
  timeZone,
  strings,
}: {
  items: readonly TimelineItem[];
  timeZone?: string;
  strings?: Partial<TimelineStrings>;
}) {
  const s = { ...DEFAULT_TIMELINE_STRINGS, ...strings };
  if (items.length === 0) {
    return <output className="block text-kit-muted">{s.empty}</output>;
  }
  return (
    <ol aria-label={s.label} className="flex flex-col gap-3 border-l border-kit-line pl-4">
      {[...items].reverse().map((item, i) => {
        const rows = changeRows(item, s.fields, timeZone);
        return (
          <li key={`${item.at}-${i}`} className="relative">
            <span
              aria-hidden="true"
              className="absolute -left-[21px] top-1.5 h-2 w-2 rounded-full bg-kit-muted"
            />
            <div className="flex flex-wrap items-center gap-2">
              <span className="font-medium" title={item.action}>
                {s.actions[item.action] ?? item.action_label ?? item.action}
              </span>
              {item.ai_draft !== null && item.ai_draft !== undefined ? (
                <AiBadge label={s.aiDraft} />
              ) : null}
              <time dateTime={item.at} className="text-sm text-kit-muted">
                {formatAt(item.at, timeZone)}
              </time>
              <span
                className="text-sm text-kit-muted"
                title={item.actor.kind === "ai" ? item.actor.sub : undefined}
              >
                {actorLine(item.actor.display, s.via[item.via] ?? item.via)}
              </span>
            </div>
            {rows.length ? (
              <ul className="mt-1 text-sm">
                {rows.map((row) => (
                  <li key={row.field}>
                    {row.label}: {row.before} → {row.after}
                  </li>
                ))}
              </ul>
            ) : null}
          </li>
        );
      })}
    </ol>
  );
}
