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
  type Row,
} from "@sandcorp-kit/ui";
import NextLink from "next/link";
import { useCallback, useEffect, useMemo, useState } from "react";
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

export default function BookingsPage() {
  const me = useMe();
  const [filter, setFilter] = useState<FilterValue>({ q: "", chips: {} });
  const [sort, setSort] = useState("-starts_at");
  const [pageNo, setPageNo] = useState(1);
  const [page, setPage] = useState<ListPage | null>(null);
  const [error, setError] = useState("");
  const [selected, setSelected] = useState<ReadonlySet<Row["id"]>>(new Set());
  const [hidden, setHidden] = useState<ReadonlySet<string>>(new Set());
  const [bulk, setBulk] = useState("");

  const query: ListQuery = useMemo(
    () => ({ q: filter.q, filter: chipFilter(filter.chips), sort, page: pageNo, page_size: 20 }),
    [filter, sort, pageNo],
  );

  const load = useCallback(async () => {
    try {
      setPage(await kit.list("/api/bookings", query));
      setError("");
    } catch (e) {
      setError(e instanceof KitApiError ? e.message : String(e));
    }
  }, [query]);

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
        onChange={(next) => {
          setFilter(next);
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
