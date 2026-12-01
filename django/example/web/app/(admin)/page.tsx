"use client";

import {
  type AiSummary,
  AiSummaryCard,
  KitApiError,
  type LinkProps,
  type Stat,
  StatTile,
  type Task,
  TaskList,
  TrendChart,
  type TrendPoint,
  useLatestGate,
} from "@sandcorp-kit/ui";
import NextLink from "next/link";
import { useCallback, useEffect, useState } from "react";
import { kit } from "@/lib/kit";

interface Dashboard {
  readonly date: string;
  readonly stats: readonly Stat[];
  readonly trend: readonly TrendPoint[];
  readonly tasks: readonly Task[];
  readonly summary: AiSummary | null;
}

function Link({ href, children, ...rest }: LinkProps) {
  return (
    <NextLink href={href} prefetch={false} {...rest}>
      {children}
    </NextLink>
  );
}

export default function DashboardPage() {
  const [data, setData] = useState<Dashboard | null>(null);
  const [error, setError] = useState("");
  const [summaryError, setSummaryError] = useState("");
  const [busy, setBusy] = useState(false);

  const gate = useLatestGate();
  const load = useCallback(async () => {
    const current = gate();
    try {
      const got = await kit.get<Dashboard>("/api/dashboard");
      if (!current()) return;
      setData(got);
      setError("");
    } catch (e) {
      if (current()) setError(e instanceof KitApiError ? e.message : String(e));
    }
  }, [gate]);
  useEffect(() => {
    void load();
  }, [load]);

  const summarize = async () => {
    setBusy(true);
    setSummaryError("");
    try {
      await kit.post("/api/dashboard/summary", {});
      await load();
    } catch (e) {
      setSummaryError(e instanceof KitApiError ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  };

  return (
    <section className="flex flex-col gap-4">
      <div className="flex flex-wrap items-baseline gap-3">
        <h1 className="text-lg font-semibold">대시보드</h1>
        {data ? <span className="text-sm text-kit-muted">기준 {data.date}</span> : null}
      </div>
      {error ? (
        <p role="alert" className="text-kit-bad">
          {error}
        </p>
      ) : null}
      {data ? (
        <>
          <AiSummaryCard
            summary={data.summary}
            onCreate={summarize}
            busy={busy}
            error={summaryError}
          />
          <div className="grid grid-cols-2 gap-4 lg:grid-cols-4">
            {data.stats.map((stat) => (
              <StatTile key={stat.key} stat={stat} />
            ))}
          </div>
          <div className="grid gap-4 lg:grid-cols-[minmax(0,2fr)_minmax(0,1fr)]">
            <TrendChart title="날짜별 예약" points={data.trend} />
            <TaskList title="할 일" items={data.tasks} link={Link} />
          </div>
        </>
      ) : null}
    </section>
  );
}
