import type { TimelineItem } from "../client/client.js";
import { AiBadge } from "../data/StatusBadge.js";

export interface TimelineStrings {
  readonly empty: string;
  readonly label: string;
  /** `booking.updated` 같은 동작 → 이름. 없으면 동작 그대로. */
  readonly actions: Readonly<Record<string, string>>;
  /** 필드 이름 → 이름. 없으면 필드 그대로. */
  readonly fields: Readonly<Record<string, string>>;
  readonly via: Readonly<Record<TimelineItem["via"], string>>;
  readonly aiDraft: string;
}

export const DEFAULT_TIMELINE_STRINGS: TimelineStrings = {
  empty: "이력이 없습니다",
  label: "처리 이력",
  actions: {},
  fields: {},
  via: { web: "웹", api: "API", mcp: "MCP", ai: "AI", job: "작업", import: "가져오기" },
  aiDraft: "AI 초안",
};

function show(value: unknown): string {
  if (value === null || value === undefined || value === "") return "—";
  return typeof value === "object" ? JSON.stringify(value) : String(value);
}

/** `YYYY-MM-DDTHH:MM:SS.ffffffZ` → 지정 시간대의 `YYYY-MM-DD HH:MM`. */
export function formatAt(at: string, timeZone = "Asia/Seoul"): string {
  const date = new Date(at);
  if (Number.isNaN(date.getTime())) return at;
  const parts = new Intl.DateTimeFormat("en-CA", {
    timeZone,
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    hourCycle: "h23",
  }).formatToParts(date);
  const p = (type: string) => parts.find((x) => x.type === type)?.value ?? "";
  return `${p("year")}-${p("month")}-${p("day")} ${p("hour")}:${p("minute")}`;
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
      {[...items].reverse().map((item, i) => (
        <li key={`${item.at}-${i}`} className="relative">
          <span
            aria-hidden="true"
            className="absolute -left-[21px] top-1.5 h-2 w-2 rounded-full bg-kit-muted"
          />
          <div className="flex flex-wrap items-center gap-2">
            <span className="font-medium">{s.actions[item.action] ?? item.action}</span>
            {item.ai_draft !== null && item.ai_draft !== undefined ? (
              <AiBadge label={s.aiDraft} />
            ) : null}
            <time dateTime={item.at} className="text-sm text-kit-muted">
              {formatAt(item.at, timeZone)}
            </time>
            <span className="text-sm text-kit-muted">
              {item.actor.display} · {s.via[item.via] ?? item.via}
            </span>
          </div>
          <ul className="mt-1 text-sm">
            {Object.entries(item.changes).map(([field, [before, after]]) => (
              <li key={field}>
                {s.fields[field] ?? field}: {show(before)} → {show(after)}
              </li>
            ))}
          </ul>
        </li>
      ))}
    </ol>
  );
}
