import { type FormEvent, useEffect, useState } from "react";
import { KitApiError, type KitClient, type ListQuery } from "../client/client.js";
import { DateField } from "../form/DateField.js";

export { DateField, isIsoDate } from "../form/DateField.js";

export interface ChipGroup {
  /** 목록 필터 경로. 여러 개를 고르면 `<경로>__in` 으로 보낸다. */
  readonly key: string;
  readonly label: string;
  readonly options: readonly { readonly value: string; readonly label: string }[];
}

export interface FilterValue {
  readonly q?: string;
  readonly chips?: Readonly<Record<string, readonly string[]>>;
  /** 기간(YYYY-MM-DD, 둘 다 포함). */
  readonly from?: string;
  readonly to?: string;
}

/** 기간 → core.yaml `filter[<경로>__gte]`·`filter[<경로>__lte]`(끝 날은 그날 끝까지). */
export function periodFilter(value: FilterValue, path: string): Record<string, string> {
  const out: Record<string, string> = {};
  if (value.from) out[`${path}__gte`] = value.from;
  if (value.to) out[`${path}__lte`] = `${value.to}T23:59:59`;
  return out;
}

/** 칩 선택 → core.yaml `filter`. 하나면 `<경로>`, 여럿이면 `<경로>__in`. */
export function chipFilter(
  chips: FilterValue["chips"] = {},
): Record<string, string | readonly string[]> {
  const out: Record<string, string | readonly string[]> = {};
  for (const [key, values] of Object.entries(chips)) {
    if (values.length === 1 && values[0] !== undefined) out[key] = values[0];
    else if (values.length > 1) out[`${key}__in`] = values;
  }
  return out;
}

export interface FilterBarStrings {
  readonly search: string;
  readonly searchPlaceholder: string;
  readonly submit: string;
  readonly from: string;
  readonly to: string;
  readonly datePlaceholder: string;
  readonly ai: string;
  readonly aiPlaceholder: string;
  readonly aiSubmit: string;
}

export function FilterBar({
  value,
  chips = [],
  onChange,
  period = false,
  onAiSearch,
  aiBusy = false,
  strings,
}: {
  value: FilterValue;
  chips?: readonly ChipGroup[];
  onChange: (next: FilterValue) => void;
  /** 기간 칸(시작·끝 날짜)을 보인다. */
  period?: boolean;
  /** 자연어 검색 칸 — AI `search` 용도에 잇는다. 주지 않으면 칸이 없다. */
  onAiSearch?: (text: string) => void;
  aiBusy?: boolean;
  strings?: Partial<FilterBarStrings>;
}) {
  const s = {
    search: "검색",
    searchPlaceholder: "이름·메모로 찾기",
    submit: "검색",
    from: "시작일",
    to: "종료일",
    datePlaceholder: "YYYY-MM-DD",
    ai: "AI 검색",
    aiPlaceholder: "예: 이번 주 미납 예약",
    aiSubmit: "AI 검색",
    ...strings,
  };
  const [draft, setDraft] = useState(value.q ?? "");
  const [ask, setAsk] = useState("");
  useEffect(() => setDraft(value.q ?? ""), [value.q]);
  const askAi = (event: FormEvent) => {
    event.preventDefault();
    if (ask.trim()) onAiSearch?.(ask.trim());
  };

  const submit = (event: FormEvent) => {
    event.preventDefault();
    onChange({ ...value, q: draft.trim() });
  };
  const flip = (key: string, option: string) => {
    const now = value.chips?.[key] ?? [];
    const next = now.includes(option) ? now.filter((v) => v !== option) : [...now, option];
    onChange({ ...value, chips: { ...value.chips, [key]: next } });
  };

  return (
    <div className="flex flex-wrap items-center gap-3">
      {/* biome-ignore lint/a11y/useSemanticElements: <search> 요소는 아직 브라우저·보조기기 지원이 고르지 않다 */}
      <form role="search" onSubmit={submit} className="flex min-w-0 flex-[1_1_15rem] gap-2">
        <input
          type="search"
          aria-label={s.search}
          placeholder={s.searchPlaceholder}
          value={draft}
          onChange={(e) => setDraft(e.target.value)}
          className="min-h-kit-row min-w-0 flex-1 rounded-kit border border-kit-line bg-kit-surface px-3"
        />
        <button type="submit" className="rounded-kit border border-kit-line bg-kit-surface px-3">
          {s.submit}
        </button>
      </form>
      {onAiSearch ? (
        <form onSubmit={askAi} className="flex min-w-0 flex-[1_1_15rem] gap-2">
          <span className="flex min-h-kit-row min-w-0 flex-1 items-center gap-2 rounded-kit border border-kit-line bg-kit-surface px-2 focus-within:border-kit-accent">
            <span
              aria-hidden="true"
              className="rounded-kit border border-kit-accent px-1 text-xs font-semibold text-kit-accent"
            >
              AI
            </span>
            <input
              type="text"
              aria-label={s.ai}
              placeholder={s.aiPlaceholder}
              value={ask}
              onChange={(e) => setAsk(e.target.value)}
              className="min-w-0 flex-1 bg-transparent outline-none"
            />
          </span>
          <button
            type="submit"
            disabled={aiBusy}
            className="rounded-kit border border-kit-line bg-kit-surface px-3 disabled:opacity-50"
          >
            {s.aiSubmit}
          </button>
        </form>
      ) : null}
      {period ? (
        <span className="flex items-center gap-1">
          <DateField
            label={s.from}
            placeholder={s.datePlaceholder}
            value={value.from ?? ""}
            onChange={(from) => onChange({ ...value, from })}
          />
          <span aria-hidden="true">~</span>
          <DateField
            label={s.to}
            placeholder={s.datePlaceholder}
            value={value.to ?? ""}
            onChange={(to) => onChange({ ...value, to })}
          />
        </span>
      ) : null}
      {chips.map((group) => (
        <fieldset key={group.key} className="flex flex-wrap items-center gap-1">
          <legend className="sr-only">{group.label}</legend>
          {group.options.map((option) => {
            const on = value.chips?.[group.key]?.includes(option.value) ?? false;
            return (
              <button
                key={option.value}
                type="button"
                aria-pressed={on}
                onClick={() => flip(group.key, option.value)}
                className={`rounded-kit border px-3 py-1 ${on ? "border-kit-accent bg-kit-accent-soft text-kit-accent" : "border-kit-line text-kit-muted"}`}
              >
                {option.label}
              </button>
            );
          })}
        </fieldset>
      ))}
    </div>
  );
}

/**
 * 목록과 같은 쿼리로 내려받는다(M7). 서버가 사유(`reason`)를 요구하면(개인정보 열) 사유 칸을 열고
 * 입력한 사유로 다시 요청한다. 그 밖의 오류는 서버 `message` 를 글자로 보인다.
 */
export function ExportButton({
  client,
  path,
  query,
  format = "xlsx",
  label = "엑셀 내보내기",
}: {
  client: KitClient;
  path: string;
  query: ListQuery;
  format?: "xlsx" | "csv";
  label?: string;
}) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [asking, setAsking] = useState(false);
  const [reason, setReason] = useState("");
  const run = async (why?: string) => {
    setBusy(true);
    setError("");
    try {
      const { blob, filename } = await client.download(
        path,
        query,
        why ? { format, reason: why } : { format },
      );
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = filename;
      a.click();
      URL.revokeObjectURL(url);
      setAsking(false);
      setReason("");
    } catch (e) {
      if (e instanceof KitApiError && e.fields.reason) {
        setAsking(true);
        if (why) setError(e.message);
      } else {
        setError(e instanceof KitApiError ? e.message : String(e));
      }
    } finally {
      setBusy(false);
    }
  };
  const submit = (event: FormEvent) => {
    event.preventDefault();
    if (reason.trim()) void run(reason.trim());
  };
  return (
    <span className="inline-flex items-center gap-2">
      <button
        type="button"
        disabled={busy}
        onClick={() => void run(asking && reason.trim() ? reason.trim() : undefined)}
        className="rounded-kit border border-kit-line bg-kit-surface px-3 py-1.5 disabled:opacity-50"
      >
        {label}
      </button>
      {asking ? (
        <form onSubmit={submit} className="inline-flex items-center gap-2">
          <input
            aria-label="내보내기 사유"
            value={reason}
            maxLength={500}
            onChange={(e) => setReason(e.target.value)}
            className="rounded-kit border border-kit-line bg-kit-surface px-3 py-1.5"
          />
          <button
            type="submit"
            disabled={busy || !reason.trim()}
            className="rounded-kit border border-kit-line bg-kit-surface px-3 py-1.5 disabled:opacity-50"
          >
            내려받기
          </button>
        </form>
      ) : null}
      {error ? (
        <span role="alert" className="text-kit-bad">
          {error}
        </span>
      ) : null}
    </span>
  );
}
