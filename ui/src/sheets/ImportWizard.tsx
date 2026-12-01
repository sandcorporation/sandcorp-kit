/**
 * 엑셀 가져오기(M8·M7) — 올리기 → 미리보기 표 + 줄 오류 → 확정 → 결과. `spec/openapi/sheets.yaml` 에 묶는다.
 * 오류 파일은 서버가 권한을 확인하고 내준다(403 이면 서버 `message` 를 그대로 보인다).
 */
import { type FormEvent, useState } from "react";
import { KitApiError, type KitClient } from "../client/client.js";
import { StatusBadge } from "../data/StatusBadge.js";

export interface ImportError {
  readonly row: number;
  readonly column: string;
  readonly code: string;
  readonly message: string;
  readonly value: string;
}

export interface ImportJob {
  readonly id: string;
  readonly spec: string;
  readonly file_name: string;
  readonly status: "uploaded" | "validated" | "committing" | "committed" | "failed" | "expired";
  readonly total: number;
  readonly valid: number;
  readonly invalid: number;
  readonly errors: readonly ImportError[];
  readonly commit_mode?: "all_or_nothing" | "valid_only" | null;
}

export interface ImportWizardStrings {
  readonly file: string;
  readonly upload: string;
  readonly counts: (job: ImportJob) => string;
  readonly row: string;
  readonly column: string;
  readonly message: string;
  readonly value: string;
  readonly mode: string;
  readonly allOrNothing: string;
  readonly validOnly: string;
  readonly commit: string;
  readonly errorsFile: string;
  readonly committed: (job: ImportJob) => string;
  readonly again: string;
  readonly steps: readonly [string, string, string];
}

const STRINGS: ImportWizardStrings = {
  file: "파일",
  upload: "올리기",
  counts: (j) => `전체 ${j.total} · 정상 ${j.valid} · 오류 ${j.invalid}`,
  row: "줄",
  column: "열",
  message: "오류",
  value: "값",
  mode: "확정 방식",
  allOrNothing: "오류가 없을 때만 전부",
  validOnly: "정상 줄만",
  commit: "확정",
  errorsFile: "오류 파일 내려받기",
  committed: (j) => `${j.file_name} 확정 · 정상 ${j.valid}줄 저장`,
  again: "다른 파일 올리기",
  steps: ["올리기", "미리보기", "결과"],
};

function message(e: unknown): string {
  return e instanceof KitApiError ? e.message : String(e);
}

function save(blob: Blob, filename: string) {
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  a.click();
  URL.revokeObjectURL(url);
}

export function ImportWizard({
  client,
  spec,
  title,
  onCommitted,
  strings,
}: {
  client: KitClient;
  /** 시트 정의 키(`/kit/sheets/specs/{key}/imports`). */
  spec: string;
  title: string;
  onCommitted?: (job: ImportJob) => void;
  strings?: Partial<ImportWizardStrings>;
}) {
  const s = { ...STRINGS, ...strings };
  const [file, setFile] = useState<File | null>(null);
  const [job, setJob] = useState<ImportJob | null>(null);
  const [mode, setMode] = useState<"all_or_nothing" | "valid_only">("all_or_nothing");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const step = job === null ? 0 : job.status === "committed" ? 2 : 1;

  const act = async (fn: () => Promise<void>) => {
    setBusy(true);
    setError("");
    try {
      await fn();
    } catch (e) {
      setError(message(e));
    } finally {
      setBusy(false);
    }
  };
  const upload = (event: FormEvent) => {
    event.preventDefault();
    if (!file) return;
    void act(async () => {
      setJob(
        await client.upload<ImportJob>(
          `/kit/sheets/specs/${encodeURIComponent(spec)}/imports`,
          file,
          file.name,
        ),
      );
    });
  };
  const commit = () =>
    act(async () => {
      if (!job) return;
      const done = await client.post<ImportJob>(
        `/kit/sheets/imports/${encodeURIComponent(job.id)}/commit`,
        { mode },
      );
      setJob(done);
      if (done.status === "committed") onCommitted?.(done);
    });
  const errorsFile = () =>
    act(async () => {
      if (!job) return;
      const { blob, filename } = await client.download(
        `/kit/sheets/imports/${encodeURIComponent(job.id)}/errors.xlsx`,
      );
      save(blob, filename === "export" ? "errors.xlsx" : filename);
    });

  return (
    <section
      aria-label={title}
      className="flex flex-col gap-4 rounded-kit border border-kit-line bg-kit-surface p-4 shadow-kit"
    >
      <h2 className="font-semibold">{title}</h2>
      <ol className="flex flex-wrap gap-2 text-sm">
        {s.steps.map((label, i) => (
          <li
            key={label}
            aria-current={i === step ? "step" : undefined}
            className={i === step ? "font-semibold text-kit-accent" : "text-kit-muted"}
          >
            {i + 1}. {label}
          </li>
        ))}
      </ol>
      {step === 0 ? (
        <form onSubmit={upload} className="flex flex-wrap items-center gap-2">
          <input
            type="file"
            aria-label={s.file}
            accept=".xlsx,.csv"
            onChange={(e) => setFile(e.target.files?.[0] ?? null)}
            className="min-w-0 flex-1"
          />
          <button
            type="submit"
            disabled={!file || busy}
            className="rounded-kit bg-kit-accent px-3 py-1.5 text-kit-surface disabled:opacity-50"
          >
            {s.upload}
          </button>
        </form>
      ) : null}
      {job && step === 1 ? (
        <div className="flex flex-col gap-3">
          <p className="flex flex-wrap items-center gap-2">
            <span className="min-w-0 break-all font-medium">{job.file_name}</span>
            <StatusBadge label={s.counts(job)} tone={job.invalid ? "warn" : "ok"} />
          </p>
          {job.errors.length ? (
            <div className="max-w-full overflow-x-auto">
              <table className="w-full text-sm">
                <caption className="sr-only">{s.message}</caption>
                <thead>
                  <tr className="border-b border-kit-line text-left text-kit-muted">
                    <th scope="col" className="p-2">
                      {s.row}
                    </th>
                    <th scope="col" className="p-2">
                      {s.column}
                    </th>
                    <th scope="col" className="p-2">
                      {s.message}
                    </th>
                    <th scope="col" className="p-2">
                      {s.value}
                    </th>
                  </tr>
                </thead>
                <tbody>
                  {job.errors.map((e) => (
                    <tr key={`${e.row}:${e.column}:${e.code}`} className="border-b border-kit-line">
                      <td className="p-2 tabular-nums">{e.row}</td>
                      <td className="p-2">{e.column}</td>
                      <td className="p-2">{e.message}</td>
                      <td className="p-2 break-all">{e.value}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          ) : null}
          <fieldset className="flex flex-wrap gap-3 text-sm">
            <legend className="mb-1 text-kit-muted">{s.mode}</legend>
            <label className="flex items-center gap-1">
              <input
                type="radio"
                name={`${spec}-mode`}
                checked={mode === "all_or_nothing"}
                onChange={() => setMode("all_or_nothing")}
              />
              {s.allOrNothing}
            </label>
            <label className="flex items-center gap-1">
              <input
                type="radio"
                name={`${spec}-mode`}
                checked={mode === "valid_only"}
                onChange={() => setMode("valid_only")}
              />
              {s.validOnly}
            </label>
          </fieldset>
          <div className="flex flex-wrap gap-2">
            <button
              type="button"
              disabled={busy}
              onClick={commit}
              className="rounded-kit bg-kit-accent px-3 py-1.5 text-kit-surface disabled:opacity-50"
            >
              {s.commit}
            </button>
            {job.invalid ? (
              <button
                type="button"
                disabled={busy}
                onClick={errorsFile}
                className="rounded-kit border border-kit-line px-3 py-1.5 disabled:opacity-50"
              >
                {s.errorsFile}
              </button>
            ) : null}
          </div>
        </div>
      ) : null}
      {job && step === 2 ? (
        <div className="flex flex-wrap items-center gap-2">
          <output className="block">{s.committed(job)}</output>
          <button
            type="button"
            onClick={() => {
              setJob(null);
              setFile(null);
            }}
            className="rounded-kit border border-kit-line px-3 py-1.5"
          >
            {s.again}
          </button>
        </div>
      ) : null}
      {error ? (
        <p role="alert" className="text-kit-bad">
          {error}
        </p>
      ) : null}
    </section>
  );
}
