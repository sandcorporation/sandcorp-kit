"use client";

import {
  Form,
  type FormValues,
  hasScope,
  KitApiError,
  type NextAction,
  NextActionBox,
  type Row,
  Timeline,
  type TimelineItem,
  useLatestGate,
} from "@sandcorp-kit/ui";
import { useParams } from "next/navigation";
import { useCallback, useEffect, useState } from "react";
import { z } from "zod";
import { FIELDS, TIMELINE_STRINGS } from "@/lib/booking";
import { kit, useMe } from "@/lib/kit";

const schema = z.object({
  status: z.enum(["requested", "confirmed", "cancelled", "expired"]).optional(),
  memo: z.string().max(200, "200자 이하로 적으세요").optional(),
});

export default function BookingDetailPage() {
  const { id } = useParams<{ id: string }>();
  const me = useMe();
  const [booking, setBooking] = useState<Row | null>(null);
  const [timeline, setTimeline] = useState<readonly TimelineItem[] | null>(null);
  const [error, setError] = useState("");
  const [next, setNext] = useState<readonly NextAction[]>([]);
  const [nextBusy, setNextBusy] = useState(false);
  const [nextDone, setNextDone] = useState("");
  const [nextError, setNextError] = useState("");

  const canAudit = hasScope(me.scopes, "audit.read");
  // 고치기·제안 뒤 다시 읽기나 다른 예약으로 옮김이 겹쳐도 마지막 읽기의 응답만 쓴다.
  const gate = useLatestGate();
  const load = useCallback(async () => {
    const current = gate();
    try {
      const got = await kit.get<Row>(`/api/bookings/${encodeURIComponent(id)}`);
      if (!current()) return;
      setBooking(got);
    } catch (e) {
      if (current()) setError(e instanceof KitApiError ? e.message : String(e));
      return;
    }
    const actions = await kit
      .get<{ data: NextAction[] }>(`/api/bookings/${encodeURIComponent(id)}/next`)
      .catch(() => ({ data: [] }));
    if (!current()) return;
    setNext(actions.data);
    if (canAudit) {
      const items = await kit.timeline("booking", id).catch(() => null);
      if (current()) setTimeline(items);
    }
  }, [id, canAudit, gate]);

  useEffect(() => {
    void load();
  }, [load]);

  const save = async (changed: FormValues) => {
    await kit.patch(`/api/bookings/${encodeURIComponent(id)}`, changed);
    await load();
  };

  const propose = async (action: NextAction) => {
    setNextBusy(true);
    setNextError("");
    try {
      await kit.post(
        `/api/bookings/${encodeURIComponent(id)}/next/${encodeURIComponent(action.key)}`,
        {},
      );
      setNextDone(`${action.label} — 승인 대기에 올렸습니다`);
      await load();
    } catch (e) {
      setNextError(e instanceof KitApiError ? e.message : String(e));
    } finally {
      setNextBusy(false);
    }
  };

  if (error) {
    return (
      <p role="alert" className="text-kit-bad">
        {error}
      </p>
    );
  }
  if (!booking) return null;

  return (
    <section className="grid gap-4 lg:grid-cols-[minmax(0,1fr)_minmax(0,24rem)]">
      <div className="flex flex-col gap-4 rounded-kit bg-kit-surface p-4 shadow-kit">
        <h1 className="text-lg font-semibold">예약 {String(booking.id)}</h1>
        <dl className="grid grid-cols-[6rem_1fr] gap-y-1">
          <dt className="text-kit-muted">학생</dt>
          <dd>{String(booking.student__name ?? "")}</dd>
          {"student__phone" in booking ? (
            <>
              <dt className="text-kit-muted">연락처</dt>
              <dd>{String(booking.student__phone)}</dd>
            </>
          ) : null}
        </dl>
        <Form
          fields={FIELDS}
          initial={booking}
          schema={schema}
          onSubmit={save}
          readOnly={!hasScope(me.scopes, "booking.update")}
        />
      </div>
      <div className="flex flex-col gap-4">
        <NextActionBox
          actions={next}
          onPropose={propose}
          busy={nextBusy}
          done={nextDone}
          error={nextError}
        />
        {timeline ? (
          <aside className="rounded-kit bg-kit-surface p-4 shadow-kit">
            <h2 className="mb-3 font-semibold">처리 이력</h2>
            <Timeline items={timeline} strings={TIMELINE_STRINGS} />
          </aside>
        ) : null}
      </div>
    </section>
  );
}
