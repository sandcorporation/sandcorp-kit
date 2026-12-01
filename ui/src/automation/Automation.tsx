/**
 * 자동화 화면 조각(M8) — `spec/openapi/ai.yaml` 의 규칙·제안·연결 모양에 묶는다.
 * 동작 버튼은 처리기(`onToggle`·`onApprove`·`onReject`)를 줄 때만 그린다 — 권한 판단은 서버가 한다.
 */
import { type FormEvent, useState } from "react";
import { AiBadge, StatusBadge, type Tone } from "../data/StatusBadge.js";

export interface AiRule {
  readonly id: number;
  readonly name: string;
  readonly trigger: string;
  readonly trigger_label?: string;
  readonly purpose?: string;
  readonly purpose_label?: string;
  readonly action: string;
  readonly action_label?: string;
  readonly mode: "auto" | "approve";
  readonly scopes: readonly string[];
  readonly enabled: boolean;
  readonly owner: string;
  readonly version: number;
  readonly runs_7d?: number;
  readonly auto_7d?: number;
  readonly pending?: number;
  readonly failed_7d?: number;
}

export type ProposalStatus =
  | "pending"
  | "approved"
  | "rejected"
  | "expired"
  | "executing"
  | "executed"
  | "failed";

export interface AiProposal {
  readonly id: string;
  readonly action: string;
  readonly action_label?: string;
  readonly status: ProposalStatus;
  readonly version: number;
  readonly origin: "mcp" | "manual" | "rule";
  readonly reason?: string;
  readonly draft_text?: string;
  readonly ai_draft?: boolean;
  readonly decision_kind?: "human" | "auto" | null;
  readonly failure?: string | null;
  readonly created_at: string;
}

export interface AiConnection {
  readonly kind: string;
  readonly name: string;
  readonly status: string;
  readonly scopes: readonly string[];
  /** 사람 읽는 이름·종류·상태(ai.yaml `listConnections`). 없으면 코드. */
  readonly label?: string;
  readonly kind_label?: string;
  readonly status_label?: string;
  /** 권한 범위 — 이 연결이 할 수 있는 일, 사람 말로. */
  readonly abilities?: readonly string[];
}

const CONNECTION_TONE: Record<string, Tone> = {
  connected: "ok",
  configured: "ok",
  active: "ok",
  fake: "warn",
  expired: "bad",
  error: "bad",
};

export function ConnectionList({
  title,
  items,
  statusLabel = (s) => s,
  empty = "연결이 없습니다",
  abilitiesLabel = "권한 범위",
}: {
  title: string;
  items: readonly AiConnection[];
  statusLabel?: (status: string) => string;
  empty?: string;
  abilitiesLabel?: string;
}) {
  return (
    <section className="flex flex-col rounded-kit border border-kit-line bg-kit-surface shadow-kit">
      <h2 className="flex items-center justify-between border-b border-kit-line p-4 font-semibold">
        {title}
        <span className="text-sm font-normal text-kit-muted">{items.length}</span>
      </h2>
      {items.length === 0 ? (
        <p className="p-4 text-kit-muted">{empty}</p>
      ) : (
        <ul>
          {items.map((c) => (
            <li
              key={`${c.kind}:${c.name}`}
              className="flex flex-col gap-1 border-b border-kit-line p-4 last:border-b-0"
            >
              <span className="flex items-center justify-between gap-2">
                <span className="min-w-0 truncate font-medium" title={c.name}>
                  {c.label ?? c.name}
                </span>
                <StatusBadge
                  label={c.status_label ?? statusLabel(c.status)}
                  tone={CONNECTION_TONE[c.status] ?? "none"}
                />
              </span>
              <span className="text-sm text-kit-muted" title={c.kind}>
                {c.kind_label ?? c.kind}
              </span>
              {(c.abilities ?? c.scopes).length ? (
                <span className="text-sm">
                  {abilitiesLabel} · {(c.abilities ?? c.scopes).join(", ")}
                </span>
              ) : null}
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}

export interface RuleCardStrings {
  readonly toggle: string;
  /** AI 단계 — 용도 이름 → 글. */
  readonly ai: (purpose: string) => string;
  readonly stats: (rule: AiRule) => string;
  readonly mode: (mode: AiRule["mode"]) => string;
}

const RULE_STRINGS: RuleCardStrings = {
  toggle: "켜기",
  ai: (p) => `AI가 ${p} 작성`,
  stats: (r) =>
    `최근 7일 ${r.runs_7d ?? 0}회 · 자동 ${r.auto_7d ?? 0} · 승인 대기 ${r.pending ?? 0} · 실패 ${r.failed_7d ?? 0}`,
  mode: (m) => (m === "auto" ? "자동 처리" : "사람 승인"),
};

/** 규칙 카드 — 트리거 → AI 판단 → 동작, 켜기/끄기(`onToggle` 이 있을 때만), 실행 수. */
export function RuleCard({
  rule,
  onToggle,
  busy = false,
  error = "",
  strings,
}: {
  rule: AiRule;
  onToggle?: (enabled: boolean) => void;
  busy?: boolean;
  error?: string;
  strings?: Partial<RuleCardStrings>;
}) {
  const s = { ...RULE_STRINGS, ...strings };
  const steps = [
    { text: rule.trigger_label ?? rule.trigger, code: rule.trigger },
    rule.purpose ? { text: s.ai(rule.purpose_label ?? rule.purpose), code: rule.purpose } : null,
    { text: rule.action_label ?? rule.action, code: rule.action },
  ].filter((v): v is { text: string; code: string } => v !== null);
  return (
    <article
      aria-label={rule.name}
      className="flex flex-col gap-3 rounded-kit border border-kit-line bg-kit-surface p-4 shadow-kit"
    >
      <header className="flex items-center justify-between gap-2">
        <h3 className="min-w-0 truncate font-semibold">{rule.name}</h3>
        {onToggle ? (
          <button
            type="button"
            role="switch"
            aria-checked={rule.enabled}
            aria-label={`${rule.name} ${s.toggle}`}
            disabled={busy}
            onClick={() => onToggle(!rule.enabled)}
            className={`relative h-6 w-11 shrink-0 rounded-full border border-kit-line transition-none disabled:opacity-50 ${rule.enabled ? "bg-kit-accent" : "bg-kit-bg"}`}
          >
            <span
              aria-hidden="true"
              className={`absolute top-0.5 h-4 w-4 rounded-full bg-kit-surface shadow ${rule.enabled ? "left-6" : "left-1"}`}
            />
          </button>
        ) : (
          <StatusBadge label={rule.enabled ? "켜짐" : "꺼짐"} tone={rule.enabled ? "ok" : "none"} />
        )}
      </header>
      <ol className="flex flex-wrap items-center gap-1 text-sm">
        {steps.map((step, i) => (
          <li key={step.code} className="flex items-center gap-1">
            {i > 0 ? <span aria-hidden="true">→</span> : null}
            <span className="rounded-kit bg-kit-bg px-2 py-0.5" title={step.code}>
              {step.text}
            </span>
          </li>
        ))}
      </ol>
      <p className="text-sm text-kit-muted">
        {s.mode(rule.mode)} · {s.stats(rule)}
      </p>
      {error ? (
        <p role="alert" className="text-sm text-kit-bad">
          {error}
        </p>
      ) : null}
    </article>
  );
}

export type RunTab = "all" | "pending" | "auto" | "failed";

export function runTabOf(p: AiProposal): Exclude<RunTab, "all"> | null {
  if (p.status === "pending") return "pending";
  if (p.status === "failed") return "failed";
  if (p.decision_kind === "auto") return "auto";
  return null;
}

const STATUS: Record<ProposalStatus, { label: string; tone: Tone }> = {
  pending: { label: "승인 대기", tone: "warn" },
  approved: { label: "승인", tone: "ok" },
  executing: { label: "실행 중", tone: "warn" },
  executed: { label: "처리됨", tone: "ok" },
  rejected: { label: "반려", tone: "none" },
  expired: { label: "만료", tone: "none" },
  failed: { label: "실패", tone: "bad" },
};

export interface RunLogStrings {
  readonly tabs: Readonly<Record<RunTab, string>>;
  readonly approve: string;
  readonly reject: string;
  readonly edit: string;
  readonly note: string;
  readonly confirmReject: string;
  readonly empty: string;
}

const RUN_STRINGS: RunLogStrings = {
  tabs: { all: "전체", pending: "승인 대기", auto: "자동 처리", failed: "실패" },
  approve: "승인",
  reject: "반려",
  edit: "초안 고치기",
  note: "반려 사유",
  confirmReject: "반려 확정",
  empty: "기록이 없습니다",
};

export function formatShort(at: string): string {
  const d = new Date(at);
  if (Number.isNaN(d.getTime())) return at;
  const parts = new Intl.DateTimeFormat("ko-KR", {
    timeZone: "Asia/Seoul",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    hourCycle: "h23",
  }).formatToParts(d);
  const get = (t: string) => parts.find((p) => p.type === t)?.value ?? "";
  return `${get("month")}-${get("day")} ${get("hour")}:${get("minute")}`;
}

function RunRow({
  item,
  onApprove,
  onReject,
  s,
}: {
  item: AiProposal;
  onApprove?: (item: AiProposal, draft?: string) => void;
  onReject?: (item: AiProposal, note: string) => void;
  s: RunLogStrings;
}) {
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState(item.draft_text ?? "");
  const [rejecting, setRejecting] = useState(false);
  const [note, setNote] = useState("");
  const status = STATUS[item.status];
  const pending = item.status === "pending";
  const reject = (event: FormEvent) => {
    event.preventDefault();
    if (note.trim()) onReject?.(item, note.trim());
  };
  return (
    <li className="flex flex-col gap-2 border-b border-kit-line p-4 last:border-b-0">
      <div className="flex flex-wrap items-start gap-3">
        <time
          dateTime={item.created_at}
          className="w-24 shrink-0 text-sm text-kit-muted tabular-nums"
        >
          {formatShort(item.created_at)}
        </time>
        <div className="flex min-w-0 flex-1 flex-col gap-1">
          <span className="flex flex-wrap items-center gap-2">
            <span className="min-w-0 break-words" title={item.action}>
              {item.reason || item.action_label || item.action}
            </span>
            {item.ai_draft ? <AiBadge /> : null}
          </span>
          {item.draft_text && !editing ? (
            <span className="whitespace-pre-line break-words text-sm text-kit-muted">
              {item.draft_text}
            </span>
          ) : null}
          {item.failure ? <span className="text-sm text-kit-bad">{item.failure}</span> : null}
        </div>
        <StatusBadge label={status.label} tone={status.tone} />
        {pending && onApprove ? (
          <span className="flex gap-2">
            <button
              type="button"
              onClick={() =>
                onApprove(item, editing && draft !== item.draft_text ? draft : undefined)
              }
              className="rounded-kit bg-kit-accent px-3 py-1 text-sm text-kit-on-accent"
            >
              {s.approve}
            </button>
            {item.draft_text !== undefined && item.draft_text !== "" ? (
              <button
                type="button"
                aria-pressed={editing}
                onClick={() => setEditing(!editing)}
                className="rounded-kit border border-kit-line px-3 py-1 text-sm"
              >
                {s.edit}
              </button>
            ) : null}
          </span>
        ) : null}
        {pending && onReject ? (
          <button
            type="button"
            aria-expanded={rejecting}
            onClick={() => setRejecting(!rejecting)}
            className="rounded-kit border border-kit-line px-3 py-1 text-sm"
          >
            {s.reject}
          </button>
        ) : null}
      </div>
      {editing ? (
        <textarea
          aria-label={s.edit}
          value={draft}
          onChange={(e) => setDraft(e.target.value)}
          rows={3}
          className="w-full rounded-kit border border-kit-line bg-kit-surface p-2 text-sm"
        />
      ) : null}
      {rejecting ? (
        <form onSubmit={reject} className="flex gap-2">
          <input
            aria-label={s.note}
            required
            value={note}
            onChange={(e) => setNote(e.target.value)}
            className="min-w-0 flex-1 rounded-kit border border-kit-line bg-kit-surface px-2"
          />
          <button type="submit" className="rounded-kit border border-kit-line px-3 py-1 text-sm">
            {s.confirmReject}
          </button>
        </form>
      ) : null}
    </li>
  );
}

/** 실행 기록 — 제안 목록을 자동 처리·승인 대기·실패 탭으로. 승인·반려·초안 고치기. */
export function RunLog({
  title,
  items,
  tab,
  onTab,
  onApprove,
  onReject,
  strings,
}: {
  title: string;
  items: readonly AiProposal[];
  tab: RunTab;
  onTab: (tab: RunTab) => void;
  onApprove?: (item: AiProposal, draft?: string) => void;
  onReject?: (item: AiProposal, note: string) => void;
  strings?: Partial<RunLogStrings>;
}) {
  const s = { ...RUN_STRINGS, ...strings };
  const count = (t: RunTab) =>
    t === "all" ? items.length : items.filter((p) => runTabOf(p) === t).length;
  const shown = tab === "all" ? items : items.filter((p) => runTabOf(p) === tab);
  const tabs: RunTab[] = ["all", "pending", "auto", "failed"];
  return (
    <section className="flex flex-col rounded-kit border border-kit-line bg-kit-surface shadow-kit">
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-kit-line p-4">
        <h2 className="font-semibold">{title}</h2>
        <div role="tablist" aria-label={title} className="flex flex-wrap gap-1">
          {tabs.map((t) => (
            <button
              key={t}
              type="button"
              role="tab"
              aria-selected={tab === t}
              onClick={() => onTab(t)}
              className={`rounded-kit px-2 py-1 text-sm ${tab === t ? "bg-kit-bg font-semibold" : "text-kit-muted"}`}
            >
              {s.tabs[t]} {count(t)}
            </button>
          ))}
        </div>
      </div>
      {shown.length === 0 ? (
        <p className="p-4 text-kit-muted">{s.empty}</p>
      ) : (
        <div role="tabpanel" aria-label={s.tabs[tab]}>
          <ul>
            {shown.map((item) => (
              <RunRow
                key={`${item.id}:${item.version}`}
                item={item}
                s={s}
                {...(onApprove ? { onApprove } : {})}
                {...(onReject ? { onReject } : {})}
              />
            ))}
          </ul>
        </div>
      )}
    </section>
  );
}
