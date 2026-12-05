"use client";

import { KitApiError } from "@sandcorp-kit/ui";
import Link from "next/link";
import { useEffect, useState } from "react";
import { type Product, won } from "@/lib/commerce";
import { kit } from "@/lib/kit";

const message = (e: unknown) => (e instanceof KitApiError ? e.message : String(e));

export default function ShopPage() {
  const [products, setProducts] = useState<Product[] | null>(null);
  const [note, setNote] = useState("");
  const [error, setError] = useState("");

  useEffect(() => {
    let live = true;
    (async () => {
      try {
        const list = await kit.get<{ items: { id: string }[] }>("/kit/commerce/products?sort=name");
        const full = await Promise.all(
          list.items.map((p) => kit.get<Product>(`/kit/commerce/products/${p.id}`)),
        );
        if (live) setProducts(full.filter((p) => p.status === "active"));
      } catch (e) {
        if (live) setError(message(e));
      }
    })();
    return () => {
      live = false;
    };
  }, []);

  const add = async (sku: string, label: string) => {
    try {
      await kit.post("/kit/commerce/cart/items", { sku, quantity: 1 });
      setNote(`${label} 1개를 담았습니다`);
      setError("");
    } catch (e) {
      setError(message(e));
    }
  };

  return (
    <section className="flex flex-col gap-4">
      <h1 className="text-lg font-semibold">상품</h1>
      {error ? (
        <p role="alert" className="text-kit-bad">
          {error}
        </p>
      ) : null}
      {note ? (
        <output className="flex flex-wrap items-center gap-3 text-kit-muted">
          {note}
          <Link href="/cart" className="text-kit-accent underline">
            장바구니 보기
          </Link>
        </output>
      ) : null}
      {products === null ? null : products.length === 0 ? (
        <div className="rounded-kit bg-kit-surface p-6 text-kit-muted shadow-kit">
          판매 중인 상품이 없습니다
        </div>
      ) : (
        <ul className="flex flex-col gap-4">
          {products.map((p) => (
            <li key={p.id} className="rounded-kit bg-kit-surface p-4 shadow-kit">
              <h2 className="font-medium">{p.name}</h2>
              <ul className="mt-2 flex flex-col gap-2">
                {p.skus
                  .filter((s) => s.active)
                  .map((s) => (
                    <li key={s.id} className="flex flex-wrap items-center justify-between gap-2">
                      <span>
                        {s.name || p.name} · {won(s.price)} · 재고 {s.stock}
                      </span>
                      <button
                        type="button"
                        disabled={s.stock < 1}
                        onClick={() => add(s.id, `${p.name} ${s.name}`.trim())}
                        className="rounded-kit border border-kit-line px-3 py-1 disabled:opacity-50"
                      >
                        담기
                      </button>
                    </li>
                  ))}
              </ul>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}
