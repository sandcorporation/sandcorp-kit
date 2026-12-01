"use client";

import {
  BulkBar,
  chipFilter,
  DataTable,
  ExportButton,
  FilterBar,
  type FilterValue,
  hasScope,
  KitApiError,
  type LinkProps,
  type ListPage,
  type ListQuery,
  periodFilter,
  type Row,
  useLatestGate,
} from "@sandcorp-kit/ui";
import NextLink from "next/link";
import { useSearchParams } from "next/navigation";
import { Suspense, useCallback, useEffect, useMemo, useState } from "react";
import { COLUMNS, STATUS } from "@/lib/booking";
import { kit, useMe } from "@/lib/kit";

function Link({ href, children, ...rest }: LinkProps) {
  return (
    <NextLink href={href} prefetch={false} {...rest}>
      {children}
    </NextLink>
  );
}

const CHIPS = [
  {
    key: "status",
    label: "상태",
    options: Object.entries(STATUS).map(([value, s]) => ({ value, label: s.label })),
  },
];

function BookingsList() {
  const me = useMe();
  const params = useSearchParams();
  const initialStatus = params.get("status");
  const [filter, setFilter] = useState<FilterValue>({
    q: "",
    chips: initialStatus ? { status: [initialStatus] } : {},
  });
  // AI 검색이 돌려준 목록 인자(서버 목록 정의가 다시 검사한다).
  const [aiFilter, setAiFilter] = useState<Readonly<Record<string, string>>>({});
  const [aiBusy, setAiBusy] = useState(false);
  const [sort, setSort] = useState("-starts_at");
  const [pageNo, setPageNo] = useState(1);
  const [page, setPage] = useState<ListPage | null>(null);
  const [error, setError] = useState("");
  const [selected, setSelected] = useState<ReadonlySet<Row["id"]>>(new Set());
  const [hidden, setHidden] = useState<ReadonlySet<string>>(new Set());
  const [bulk, setBulk] = useState("");

  const query: ListQuery = useMemo(
    () => ({
      q: filter.q,
      filter: { ...chipFilter(filter.chips), ...periodFilter(filter, "starts_at"), ...aiFilter },
      sort,
      page: pageNo,
      page_size: 20,
    }),
    [filter, aiFilter, sort, pageNo],
  );

  // 조건이 빨리 바뀌면 응답 순서가 뒤집힐 수 있다 — 마지막 요청의 응답만 쓴다.
  const listGate = useLatestGate();
  const aiGate = useLatestGate();
  const load = useCallback(async () => {
    const current = listGate();
    try {
      const got = await kit.list("/api/bookings", query);
      if (!current()) return;
      setPage(got);
      setError("");
    } catch (e) {
      if (!current()) return;
      setError(e instanceof KitApiError ? e.message : String(e));
    }
  }, [query, listGate]);

  useEffect(() => {
    void load();
  }, [load]);

  const cancelSelected = async () => {
    const ids = [...selected];
    const failed: string[] = [];
    for (const id of ids) {
      try {
        await kit.patch(`/api/bookings/${id}`, { status: "cancelled" });
      } catch (e) {
        failed.push(`${id}: ${e instanceof KitApiError ? e.message : String(e)}`);
      }
    }
    setBulk(failed.length ? failed.join(" / ") : `${ids.length}건 취소했습니다`);
    setSelected(new Set());
    await load();
  };

  const aiSearch = async (text: string) => {
    const current = aiGate();
    setAiBusy(true);
    try {
      const found = await kit.post<{ query: { q?: string; filter?: Record<string, string> } }>(
        "/api/bookings/search",
        { text },
      );
      // 그 사이 다른 AI 검색이나 손으로 바꾼 조건이 있으면 늦은 답은 버린다.
      if (!current()) return;
      setFilter({ q: found.query.q ?? "", chips: {} });
      setAiFilter(found.query.filter ?? {});
      setPageNo(1);
      setError("");
    } catch (e) {
      if (current()) setError(e instanceof KitApiError ? e.message : String(e));
    } finally {
      if (current()) setAiBusy(false);
    }
  };

  const canUpdate = hasScope(me.scopes, "booking.update");

  return (
    <section className="flex flex-col gap-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h1 className="text-lg font-semibold">예약</h1>
        <ExportButton client={kit} path="/api/bookings/export" query={query} />
      </div>
      <FilterBar
        value={filter}
        chips={CHIPS}
        period
        onAiSearch={aiSearch}
        aiBusy={aiBusy}
        onChange={(next) => {
          aiGate();
          setAiBusy(false);
          setFilter(next);
          setAiFilter({});
          setPageNo(1);
        }}
      />
      {canUpdate ? (
        <BulkBar count={selected.size}>
          <button
            type="button"
            onClick={cancelSelected}
            className="rounded-kit border border-kit-line bg-kit-surface px-3 py-1"
          >
            선택 취소
          </button>
        </BulkBar>
      ) : null}
      {bulk ? <output className="block text-kit-muted">{bulk}</output> : null}
      {error ? (
        <p role="alert" className="text-kit-bad">
          {error}
        </p>
      ) : null}
      {page ? (
        <DataTable
          caption="예약 목록"
          columns={COLUMNS}
          page={page}
          sort={sort}
          onSort={setSort}
          onPage={setPageNo}
          hidden={hidden}
          onHiddenChange={setHidden}
          {...(canUpdate ? { selected, onSelectedChange: setSelected } : {})}
          rowHref={(row) => `/bookings/${row.id}`}
          link={Link}
        />
      ) : null}
    </section>
  );
}

export default function BookingsPage() {
  return (
    <Suspense>
      <BookingsList />
    </Suspense>
  );
}
