"use client";

import {
  DataTable,
  ExportButton,
  FilterBar,
  type FilterValue,
  hasScope,
  ImportWizard,
  KitApiError,
  type LinkProps,
  type ListPage,
  type ListQuery,
  useLatestGate,
} from "@sandcorp-kit/ui";
import NextLink from "next/link";
import { useCallback, useEffect, useMemo, useState } from "react";
import { kit, useMe } from "@/lib/kit";
import { STUDENT_COLUMNS } from "@/lib/student";

function Link({ href, children, ...rest }: LinkProps) {
  return (
    <NextLink href={href} prefetch={false} {...rest}>
      {children}
    </NextLink>
  );
}

export default function StudentsPage() {
  const me = useMe();
  const canRead = hasScope(me.scopes, "student.read");
  const [filter, setFilter] = useState<FilterValue>({ q: "", chips: {} });
  const [sort, setSort] = useState("name");
  const [pageNo, setPageNo] = useState(1);
  const [page, setPage] = useState<ListPage | null>(null);
  const [error, setError] = useState("");
  const [hidden, setHidden] = useState<ReadonlySet<string>>(new Set());

  const query: ListQuery = useMemo(
    () => ({ q: filter.q, filter: {}, sort, page: pageNo, page_size: 20 }),
    [filter.q, sort, pageNo],
  );

  // 검색을 빨리 바꾸면 응답 순서가 뒤집힐 수 있다 — 마지막 요청의 응답만 쓴다.
  const gate = useLatestGate();
  const load = useCallback(async () => {
    if (!canRead) return;
    const current = gate();
    try {
      const got = await kit.list("/api/students", query);
      if (!current()) return;
      setPage(got);
      setError("");
    } catch (e) {
      if (current()) setError(e instanceof KitApiError ? e.message : String(e));
    }
  }, [query, gate, canRead]);

  useEffect(() => {
    void load();
  }, [load]);

  return (
    <section className="flex flex-col gap-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h1 className="text-lg font-semibold">수강생</h1>
        {hasScope(me.scopes, "student.update") ? (
          <ExportButton
            client={kit}
            path="/api/students/template.xlsx"
            query={{}}
            label="양식 내려받기"
          />
        ) : null}
      </div>
      {canRead ? (
        <FilterBar
          value={filter}
          onChange={(next) => {
            setFilter(next);
            setPageNo(1);
          }}
        />
      ) : null}
      {error ? (
        <p role="alert" className="text-kit-bad">
          {error}
        </p>
      ) : null}
      {canRead && page ? (
        <DataTable
          caption="수강생 목록"
          columns={STUDENT_COLUMNS}
          page={page}
          sort={sort}
          onSort={setSort}
          onPage={setPageNo}
          hidden={hidden}
          onHiddenChange={setHidden}
          rowHref={(row) => `/students/${row.id}`}
          link={Link}
        />
      ) : null}
      {hasScope(me.scopes, "sheets.import") ? (
        <ImportWizard
          client={kit}
          spec="students"
          title="수강생 일괄 등록"
          onCommitted={() => void load()}
        />
      ) : (
        <p className="rounded-kit bg-kit-surface p-6 text-kit-muted shadow-kit">
          {canRead ? "일괄 등록 권한이 없습니다" : "수강생 목록을 볼 권한이 없습니다"}
        </p>
      )}
    </section>
  );
}
