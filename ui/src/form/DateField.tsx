import { useEffect, useState } from "react";

const ISO_DATE = /^(\d{4})-(\d{2})-(\d{2})$/;

/** `YYYY-MM-DD` 꼴이고 달력에 있는 날인가(2026-13-45·2026-02-30 은 아니다). */
export function isIsoDate(text: string): boolean {
  const m = ISO_DATE.exec(text);
  if (!m) return false;
  const [y, mo, d] = [Number(m[1]), Number(m[2]), Number(m[3])];
  const at = new Date(Date.UTC(y, mo - 1, d));
  return at.getUTCFullYear() === y && at.getUTCMonth() === mo - 1 && at.getUTCDate() === d;
}

export interface DateFieldProps {
  /** 보이는 라벨이 없을 때의 이름(`aria-label`). `<label htmlFor>` 가 있으면 비운다. */
  readonly label?: string | undefined;
  readonly value: string;
  /** 빈 값이거나 실제 날짜일 때만 부른다. */
  readonly onChange: (value: string) => void;
  /** 칸의 글이 쓸 수 있는 값인지 바뀔 때. */
  readonly onValidity?: ((valid: boolean) => void) | undefined;
  readonly placeholder?: string | undefined;
  readonly id?: string | undefined;
  readonly name?: string | undefined;
  readonly disabled?: boolean | undefined;
  readonly invalid?: boolean | undefined;
  readonly describedBy?: string | undefined;
  readonly required?: boolean | undefined;
  readonly className?: string | undefined;
}

/** 날짜 칸 — 브라우저 로캘과 무관하게 `YYYY-MM-DD`. 꼴과 달력이 맞거나 비었을 때만 알린다. */
export function DateField({
  label,
  value,
  onChange,
  onValidity,
  placeholder = "YYYY-MM-DD",
  id,
  name,
  disabled,
  invalid,
  describedBy,
  required,
  className = "min-h-kit-row w-[8.5rem] rounded-kit border bg-kit-surface px-2",
}: DateFieldProps) {
  const [draft, setDraft] = useState(value);
  useEffect(() => setDraft(value), [value]);
  const valid = draft === "" || isIsoDate(draft);
  return (
    <input
      type="text"
      inputMode="numeric"
      id={id}
      name={name}
      disabled={disabled}
      aria-label={label}
      aria-invalid={!valid || invalid ? true : undefined}
      aria-describedby={describedBy}
      aria-required={required ? true : undefined}
      placeholder={placeholder}
      maxLength={10}
      value={draft}
      onChange={(e) => {
        const next = e.target.value;
        setDraft(next);
        const ok = next === "" || isIsoDate(next);
        onValidity?.(ok);
        if (ok) onChange(next);
      }}
      className={`${className} tabular-nums ${valid && !invalid ? "border-kit-line" : "border-kit-bad"}`}
    />
  );
}
