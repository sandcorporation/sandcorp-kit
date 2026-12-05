"use client";

import { KitApiError, type ListQuery } from "@sandcorp-kit/ui";
import { type FormEvent, useState } from "react";
import { kit } from "@/lib/kit";

/** 예약 엑셀 내보내기 — 개인정보 열이 든 목록이라 사유 칸을 처음부터 두고, 사유가 있어야 누른다. */
export function ReasonExport({ query }: { query: ListQuery }) {
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const submit = async (event: FormEvent) => {
    event.preventDefault();
    const why = reason.trim();
    if (!why) return;
    setBusy(true);
    setError("");
    try {
      const { blob, filename } = await kit.download("/api/bookings/export", query, {
        format: "xlsx",
        reason: why,
      });
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = filename;
      a.click();
      URL.revokeObjectURL(url);
      setReason("");
    } catch (e) {
      setError(e instanceof KitApiError ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  };
  return (
    <form onSubmit={submit} className="inline-flex flex-wrap items-center gap-2">
      <input
        aria-label="내보내기 사유"
        placeholder="내보내기 사유"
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
        엑셀 내보내기
      </button>
      {error ? (
        <span role="alert" className="text-kit-bad">
          {error}
        </span>
      ) : null}
    </form>
  );
}
