"use client";

import { KitApiError, useLatestGate } from "@sandcorp-kit/ui";
import { useRouter } from "next/navigation";
import { useCallback, useEffect, useState } from "react";
import { type Cart, type OrderRow, won } from "@/lib/commerce";
import { kit } from "@/lib/kit";

const message = (e: unknown) => (e instanceof KitApiError ? e.message : String(e));

export default function CartPage() {
  const router = useRouter();
  const [cart, setCart] = useState<Cart | null>(null);
  const [error, setError] = useState("");

  // 수량을 빨리 바꾸거나 다시 읽기가 겹치면 응답 순서가 뒤집힌다 — 마지막 요청의 장바구니만 쓴다.
  const gate = useLatestGate();
  const load = useCallback(async () => {
    const current = gate();
    try {
      const got = await kit.get<Cart>("/kit/commerce/cart");
      if (current()) setCart(got);
    } catch (e) {
      if (current()) setError(message(e));
    }
  }, [gate]);
  useEffect(() => {
    void load();
  }, [load]);

  const setQuantity = async (sku: string, quantity: number) => {
    const current = gate();
    try {
      const got = await kit.post<Cart>(`/kit/commerce/cart/items/${sku}`, { quantity });
      if (!current()) return;
      setCart(got);
      setError("");
    } catch (e) {
      if (current()) setError(message(e));
    }
  };

  const checkout = async () => {
    try {
      const order = await kit.post<OrderRow>("/kit/commerce/cart/checkout");
      router.push(`/orders?placed=${order.id}`);
    } catch (e) {
      setError(message(e));
      await load();
    }
  };

  const blocked = cart?.lines.some((l) => !l.available) ?? false;

  return (
    <section className="flex flex-col gap-4">
      <h1 className="text-lg font-semibold">장바구니</h1>
      {error ? (
        <p role="alert" className="text-kit-bad">
          {error}
        </p>
      ) : null}
      {cart === null ? null : cart.lines.length === 0 ? (
        <div className="rounded-kit bg-kit-surface p-6 text-kit-muted shadow-kit">
          장바구니가 비었습니다
        </div>
      ) : (
        <div className="flex flex-col gap-3 rounded-kit bg-kit-surface p-4 shadow-kit">
          <ul className="flex flex-col gap-2">
            {cart.lines.map((l) => (
              <li key={l.sku} className="flex flex-wrap items-center justify-between gap-2">
                <span>
                  {l.option && l.option !== l.product ? `${l.product} ${l.option}` : l.product} ·{" "}
                  {won(l.unit_price)}
                  {l.available ? "" : " (판매 중지)"}
                </span>
                <span className="flex items-center gap-2">
                  <label>
                    <span className="sr-only">
                      {`${l.product} ${l.option !== l.product ? l.option : ""} 수량`.replace(
                        "  ",
                        " ",
                      )}
                    </span>
                    <input
                      type="number"
                      min={1}
                      defaultValue={l.quantity}
                      onBlur={(e) => {
                        const n = Number(e.target.value);
                        if (n >= 1 && n !== l.quantity) void setQuantity(l.sku, n);
                      }}
                      className="w-16 rounded-kit border border-kit-line px-2 py-1"
                    />
                  </label>
                  <span>{won(l.amount)}</span>
                </span>
              </li>
            ))}
          </ul>
          <div className="flex items-center justify-between">
            <strong>합계 {won(cart.total)}</strong>
            <button
              type="button"
              disabled={blocked}
              onClick={checkout}
              className="rounded-kit border border-kit-line px-3 py-1 disabled:opacity-50"
            >
              주문하기
            </button>
          </div>
        </div>
      )}
    </section>
  );
}
