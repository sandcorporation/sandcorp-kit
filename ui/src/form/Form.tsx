import { type FormEvent, useEffect, useId, useState } from "react";
import type { ZodType } from "zod";
import { KitApiError } from "../client/client.js";
import { DateField } from "./DateField.js";

export type FieldKind = "text" | "textarea" | "number" | "money" | "date" | "select" | "phone";

export interface FieldDef {
  readonly name: string;
  readonly label: string;
  readonly kind: FieldKind;
  readonly required?: boolean;
  readonly options?: readonly { readonly value: string; readonly label: string }[];
}

export type FormValues = Readonly<Record<string, unknown>>;

export interface FormStrings {
  readonly submit: string;
  readonly saved: string;
  readonly required: string;
  /** 서버 `fields` 오류 코드 → 문구. 모르는 코드는 `unknown(code)`. */
  readonly codes: Readonly<Record<string, string>>;
  readonly unknown: (code: string) => string;
}

export const DEFAULT_FORM_STRINGS: FormStrings = {
  submit: "저장",
  saved: "저장했습니다",
  required: "필수",
  codes: {
    required: "필수 항목입니다",
    invalid: "값이 올바르지 않습니다",
    invalid_choice: "고를 수 없는 값입니다",
    not_allowed: "바꿀 수 없는 항목입니다",
  },
  unknown: (code) => `값이 올바르지 않습니다 (${code})`,
};

export interface FormProps {
  readonly fields: readonly FieldDef[];
  /** 서버가 준 객체. 여기 없는 키의 칸은 그리지 않는다. 새 객체를 주면 칸을 그 값으로 맞춘다. */
  readonly initial: FormValues;
  /** 바뀐 칸만 담은 값을 검사한다(zod). 오류 메시지는 스키마가 정한다. */
  readonly schema: ZodType<FormValues>;
  /** 바뀐 칸만 보낸다. `KitApiError` 를 던지면 `fields` 를 칸에, 나머지를 폼 위에 보인다. */
  readonly onSubmit: (changed: FormValues) => Promise<void>;
  readonly readOnly?: boolean;
  readonly strings?: Partial<FormStrings>;
}

function display(value: unknown): string {
  return value === null || value === undefined ? "" : String(value);
}

function parse(kind: FieldKind, raw: string): unknown {
  if (kind === "number") return raw === "" ? null : Number(raw);
  if (kind === "money") {
    const digits = raw.replace(/[^\d-]/g, "");
    return digits === "" ? null : Number(digits);
  }
  return raw;
}

const box =
  "min-h-kit-row w-full rounded-kit border bg-kit-surface px-3 text-kit-fg disabled:bg-kit-bg";

export function Form({ fields, initial, schema, onSubmit, readOnly = false, strings }: FormProps) {
  const s = {
    ...DEFAULT_FORM_STRINGS,
    ...strings,
    codes: { ...DEFAULT_FORM_STRINGS.codes, ...strings?.codes },
  };
  const id = useId();
  const shown = fields.filter((f) => Object.hasOwn(initial, f.name));
  const fromInitial = () =>
    Object.fromEntries(shown.map((f) => [f.name, display(initial[f.name])]));
  const [draft, setDraft] = useState<Record<string, string>>(fromInitial);
  // 서버 값이 달라지면(저장 뒤 다시 읽기) 칸을 그 값으로 맞춘다. 같은 값을 다시 읽은 것이면
  // 입력 중인 칸을 덮지 않는다.
  const signature = JSON.stringify(fromInitial());
  // biome-ignore lint/correctness/useExhaustiveDependencies: 서버 값이 달라질 때만
  useEffect(() => setDraft(JSON.parse(signature) as Record<string, string>), [signature]);
  const [errors, setErrors] = useState<Record<string, string[]>>({});
  // 날짜 칸에 실제 날짜가 아닌 글이 남은 칸(값은 마지막 바른 날짜에 머문다).
  const [badDates, setBadDates] = useState<ReadonlySet<string>>(new Set());
  const [alert, setAlert] = useState("");
  const [done, setDone] = useState(false);
  const [busy, setBusy] = useState(false);

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    setDone(false);
    setAlert("");
    const changed: Record<string, unknown> = {};
    for (const f of shown) {
      const value = draft[f.name] ?? "";
      if (value !== display(initial[f.name])) changed[f.name] = parse(f.kind, value);
    }
    const missing = shown.filter((f) => f.required && (draft[f.name] ?? "").trim() === "");
    const result = schema.safeParse(changed);
    const local: Record<string, string[]> = {};
    for (const f of missing) local[f.name] = [s.codes.required ?? s.required];
    for (const name of badDates) local[name] = [s.codes.invalid ?? s.unknown("invalid")];
    if (!result.success) {
      for (const issue of result.error.issues) {
        const key = String(issue.path[0] ?? "");
        local[key] = [...(local[key] ?? []), issue.message];
      }
    }
    setErrors(local);
    if (Object.keys(local).length > 0) return;
    setBusy(true);
    try {
      await onSubmit(changed);
      setDone(true);
    } catch (e) {
      if (!(e instanceof KitApiError)) throw e;
      const byField: Record<string, string[]> = {};
      const stray: string[] = [];
      for (const [name, codes] of Object.entries(e.fields)) {
        const text = codes.map((c) => s.codes[c] ?? s.unknown(c));
        if (shown.some((f) => f.name === name)) byField[name] = text;
        else stray.push(...text);
      }
      setErrors(byField);
      if (Object.keys(byField).length === 0 || stray.length > 0)
        setAlert([e.message, ...stray].join(" "));
    } finally {
      setBusy(false);
    }
  };

  return (
    <form noValidate onSubmit={submit} className="flex flex-col gap-4">
      {alert ? (
        <p
          role="alert"
          className="rounded-kit border border-kit-line bg-kit-bg px-3 py-2 text-kit-bad"
        >
          {alert}
        </p>
      ) : null}
      {shown.map((f) => {
        const fid = `${id}-${f.name}`;
        const err = errors[f.name];
        const common = {
          id: fid,
          name: f.name,
          disabled: readOnly,
          "aria-invalid": err ? true : undefined,
          "aria-describedby": err ? `${fid}-err` : undefined,
          "aria-required": f.required ? true : undefined,
          value: draft[f.name] ?? "",
          className: `${box} ${err ? "border-kit-bad" : "border-kit-line"}`,
        } as const;
        const set = (value: string) => setDraft((d) => ({ ...d, [f.name]: value }));
        return (
          <div key={f.name} className="flex flex-col gap-1">
            <label htmlFor={fid} className="font-medium">
              {f.label}
              {f.required ? (
                <span className="ml-1 text-kit-bad" title={s.required}>
                  *
                </span>
              ) : null}
            </label>
            {f.kind === "select" ? (
              <select {...common} onChange={(e) => set(e.target.value)}>
                {(f.options ?? []).map((o) => (
                  <option key={o.value} value={o.value}>
                    {o.label}
                  </option>
                ))}
              </select>
            ) : f.kind === "textarea" ? (
              <textarea
                {...common}
                rows={3}
                className={`${common.className} py-2`}
                onChange={(e) => set(e.target.value)}
              />
            ) : f.kind === "date" ? (
              <DateField
                id={fid}
                name={f.name}
                disabled={readOnly}
                invalid={Boolean(err)}
                describedBy={err ? `${fid}-err` : undefined}
                required={f.required}
                value={draft[f.name] ?? ""}
                className={box}
                onChange={set}
                onValidity={(ok) =>
                  setBadDates((bad) => {
                    const next = new Set(bad);
                    if (ok) next.delete(f.name);
                    else next.add(f.name);
                    return next;
                  })
                }
              />
            ) : (
              <input
                {...common}
                type={f.kind === "number" ? "number" : f.kind === "phone" ? "tel" : "text"}
                inputMode={f.kind === "money" ? "numeric" : undefined}
                onChange={(e) => set(e.target.value)}
              />
            )}
            {err ? (
              <p id={`${fid}-err`} className="text-sm text-kit-bad">
                {err.join(" ")}
              </p>
            ) : null}
          </div>
        );
      })}
      {readOnly ? null : (
        <div className="flex items-center gap-3">
          <button
            type="submit"
            disabled={busy}
            className="min-h-kit-row rounded-kit bg-kit-accent px-4 text-kit-on-accent disabled:opacity-50"
          >
            {s.submit}
          </button>
          {done ? <output className="text-kit-muted">{s.saved}</output> : null}
        </div>
      )}
    </form>
  );
}
