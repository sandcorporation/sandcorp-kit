"use client";

import { KitApiError, useLatestGate } from "@sandcorp-kit/ui";
import { useSearchParams } from "next/navigation";
import { Suspense, useCallback, useEffect, useState } from "react";
import { ORDER_STATUS, type OrderRow, won } from "@/lib/commerce";
import { kit } from "@/lib/kit";

const message = (e: unknown) => (e instanceof KitApiError ? e.message : String(e));

function Orders() {
  const placed = useSearchParams().get("placed");
  const [rows, setRows] = useState<OrderRow[] | null>(null);
  const [error, setError] = useState("");

  // 취소를 잇달아 누르면 다시 읽기가 겹쳐 응답 순서가 뒤집힌다 — 마지막 요청의 목록만 쓴다.
  const gate = useLatestGate();
  const load = useCallback(async () => {
    const current = gate();
    try {
      const got = await kit.get<{ items: OrderRow[] }>("/kit/commerce/orders?sort=-created_at");
      if (current()) setRows(got.items);
    } catch (e) {
      if (current()) setError(message(e));
    }
  }, [gate]);
  useEffect(() => {
    void load();
  }, [load]);

  const cancel = async (id: string) => {
    try {
      await kit.post(`/kit/commerce/orders/${id}/cancel`);
      setError("");
    } catch (e) {
      setError(message(e));
    }
    await load();
  };

  return (
    <section className="flex flex-col gap-4">
      <h1 className="text-lg font-semibold">내 주문</h1>
      {error ? (
        <p role="alert" className="text-kit-bad">
          {error}
        </p>
      ) : null}
      {rows === null ? null : rows.length === 0 ? (
        <div className="rounded-kit bg-kit-surface p-6 text-kit-muted shadow-kit">
          주문이 없습니다
        </div>
      ) : (
        <ul className="flex flex-col gap-2">
          {rows.map((o) => (
            <li
              key={o.id}
              className="flex flex-wrap items-center justify-between gap-2 rounded-kit bg-kit-surface p-4 shadow-kit"
              aria-current={o.id === placed ? "true" : undefined}
            >
              <span>
                {o.id} · {won(o.total)}
              </span>
              <span className="flex items-center gap-2">
                <span>{ORDER_STATUS[o.status] ?? o.status}</span>
                {o.status === "pending_payment" ? (
                  <button
                    type="button"
                    onClick={() => cancel(o.id)}
                    className="rounded-kit border border-kit-line px-2 py-1"
                  >
                    취소
                  </button>
                ) : null}
              </span>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}

export default function OrdersPage() {
  return (
    <Suspense>
      <Orders />
    </Suspense>
  );
}
