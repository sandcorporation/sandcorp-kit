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

interface AiQuery {
  readonly q: string;
  readonly filter: Readonly<Record<string, string>>;
}
const NO_AI: AiQuery = { q: "", filter: {} };

/** AI 가 정한 조건을 사람이 읽는 한 줄로 — 상태·기간·검색어. */
function describeAi(ai: AiQuery): string {
  const parts: string[] = [];
  const status = ai.filter.status;
  if (status) parts.push(`상태 ${STATUS[status as keyof typeof STATUS]?.label ?? status}`);
  const from = ai.filter.starts_at__gte?.slice(0, 10);
  const to = ai.filter.starts_at__lte?.slice(0, 10);
  if (from || to) parts.push(from === to ? `날짜 ${from}` : `기간 ${from ?? ""} ~ ${to ?? ""}`);
  if (ai.q) parts.push(`검색어 ${ai.q}`);
  return parts.join(" · ") || "조건 없음";
}

function BookingsList() {
  const me = useMe();
  const params = useSearchParams();
  const initialStatus = params.get("status");
  const [filter, setFilter] = useState<FilterValue>({
    q: "",
    chips: initialStatus ? { status: [initialStatus] } : {},
  });
  // AI 검색이 돌려준 목록 인자(서버 목록 정의가 다시 검사한다). 이름 검색 칸(`filter.q`)과 따로 둔다.
  const [ai, setAi] = useState<AiQuery>(NO_AI);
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
      q: filter.q || ai.q,
      filter: { ...chipFilter(filter.chips), ...periodFilter(filter, "starts_at"), ...ai.filter },
      sort,
      page: pageNo,
      page_size: 20,
    }),
    [filter, ai, sort, pageNo],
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
      // 이름 검색 칸은 그대로 두고, 같은 조건 칸(상태·기간)만 AI 조건으로 바꾼다.
      setFilter({ q: filter.q, chips: {} });
      setAi({ q: found.query.q ?? "", filter: found.query.filter ?? {} });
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
          setAi(NO_AI);
          setPageNo(1);
        }}
      />
      {ai !== NO_AI ? (
        <output data-testid="ai-condition" className="flex flex-wrap items-center gap-2">
          <span className="text-kit-muted">AI 검색 조건</span>
          <span>{describeAi(ai)}</span>
          <button
            type="button"
            onClick={() => {
              setAi(NO_AI);
              setPageNo(1);
            }}
            className="rounded-kit border border-kit-line px-2 py-0.5 text-sm"
          >
            해제
          </button>
        </output>
      ) : null}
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
