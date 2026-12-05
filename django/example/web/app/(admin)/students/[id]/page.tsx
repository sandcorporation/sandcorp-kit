"use client";

import { KitApiError, type ListPage, type Row, useLatestGate } from "@sandcorp-kit/ui";
import NextLink from "next/link";
import { useParams } from "next/navigation";
import { useCallback, useEffect, useState } from "react";
import { STATUS } from "@/lib/booking";
import { kit } from "@/lib/kit";
import { STUDENT_FIELDS } from "@/lib/student";

export default function StudentDetailPage() {
  const { id } = useParams<{ id: string }>();
  const [student, setStudent] = useState<Row | null>(null);
  const [bookings, setBookings] = useState<ListPage | null>(null);
  const [error, setError] = useState("");

  const gate = useLatestGate();
  const load = useCallback(async () => {
    const current = gate();
    try {
      const got = await kit.get<Row>(`/api/students/${encodeURIComponent(id)}`);
      if (!current()) return;
      setStudent(got);
    } catch (e) {
      if (current()) setError(e instanceof KitApiError ? e.message : String(e));
      return;
    }
    // 이 학생의 예약 — 목록과 같은 규약(이름은 목록처럼 마스킹돼 온다).
    const list = await kit
      .list("/api/bookings", { q: "", filter: { student: id }, sort: "-starts_at", page: 1 })
      .catch(() => null);
    if (current()) setBookings(list);
  }, [id, gate]);

  useEffect(() => {
    void load();
  }, [load]);

  if (error) {
    return (
      <p role="alert" className="text-kit-bad">
        {error}
      </p>
    );
  }
  if (!student) return null;

  return (
    <section className="flex flex-col gap-4">
      <NextLink href="/students" className="text-kit-accent hover:underline">
        수강생 목록
      </NextLink>
      <div className="flex flex-col gap-4 rounded-kit bg-kit-surface p-4 shadow-kit">
        <h1 className="text-lg font-semibold">{String(student.name ?? `수강생 ${id}`)}</h1>
        <dl className="grid grid-cols-[8rem_1fr] gap-y-1">
          {STUDENT_FIELDS.filter((f) => f.key in student).map((f) => (
            <div key={f.key} className="contents">
              <dt className="text-kit-muted">{f.label}</dt>
              <dd>{String(student[f.key])}</dd>
            </div>
          ))}
        </dl>
      </div>
      {bookings ? (
        <div className="rounded-kit bg-kit-surface p-4 shadow-kit">
          <h2 className="mb-3 font-semibold">예약</h2>
          {bookings.items.length === 0 ? (
            <p className="text-kit-muted">예약이 없습니다</p>
          ) : (
            <ul className="flex flex-col gap-1">
              {bookings.items.map((b) => (
                <li key={String(b.id)}>
                  <NextLink href={`/bookings/${b.id}`} className="text-kit-accent hover:underline">
                    {String(b.course__name ?? "")} · {String(b.starts_at ?? "").slice(0, 10)}
                  </NextLink>{" "}
                  <span className="text-kit-muted">
                    {STATUS[b.status as keyof typeof STATUS]?.label ?? String(b.status)}
                  </span>
                </li>
              ))}
            </ul>
          )}
        </div>
      ) : null}
    </section>
  );
}
