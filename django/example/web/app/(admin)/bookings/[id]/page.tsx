"use client";

import {
  Form,
  type FormValues,
  hasScope,
  KitApiError,
  type Row,
  Timeline,
  type TimelineItem,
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

  const canAudit = hasScope(me.scopes, "audit.read");
  const load = useCallback(async () => {
    try {
      setBooking(await kit.get<Row>(`/api/bookings/${encodeURIComponent(id)}`));
    } catch (e) {
      setError(e instanceof KitApiError ? e.message : String(e));
      return;
    }
    if (canAudit) {
      setTimeline(await kit.timeline("booking", id).catch(() => null));
    }
  }, [id, canAudit]);

  useEffect(() => {
    void load();
  }, [load]);

  const save = async (changed: FormValues) => {
    await kit.patch(`/api/bookings/${encodeURIComponent(id)}`, changed);
    await load();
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
      {timeline ? (
        <aside className="rounded-kit bg-kit-surface p-4 shadow-kit">
          <h2 className="mb-3 font-semibold">처리 이력</h2>
          <Timeline items={timeline} strings={TIMELINE_STRINGS} />
        </aside>
      ) : null}
    </section>
  );
}
