import type { ReactNode } from "react";
import type { ListPage, Row } from "../client/client.js";
import { type LinkComponent, useKitShell } from "../shell/AppShell.js";
import { StatusBadge, type Tone } from "./StatusBadge.js";

export interface Column<R extends Row = Row> {
  readonly key: string;
  readonly label: string;
  readonly sortable?: boolean;
  /** 값 → 글자. 결과는 텍스트 노드로만 그린다. */
  readonly format?: (value: unknown, row: R) => string;
  /** 값 → 배지(이름·점 색). 있으면 상태 배지로 그린다. */
  readonly badge?: Readonly<Record<string, { readonly label: string; readonly tone: Tone }>>;
}

export interface DataTableStrings {
  readonly empty: string;
  readonly selectAll: string;
  readonly selectRow: (id: Row["id"]) => string;
  readonly columns: string;
  readonly prev: string;
  readonly next: string;
  readonly summary: (total: number, page: number, pages: number) => string;
  /** 카드 목록의 정렬 고르기. */
  readonly sort: string;
  readonly sortOption: (label: string, descending: boolean) => string;
}

export const DEFAULT_TABLE_STRINGS: DataTableStrings = {
  empty: "결과가 없습니다",
  selectAll: "모두 선택",
  selectRow: (id) => `${id} 선택`,
  columns: "열",
  prev: "이전",
  next: "다음",
  summary: (total, page, pages) => `총 ${total.toLocaleString("ko-KR")}건 · ${page}/${pages}쪽`,
  sort: "정렬",
  sortOption: (label, descending) => `${label} ${descending ? "내림차순" : "오름차순"}`,
};

/** `table` 은 PC 표, `cards` 는 모바일 카드 목록. 생략하면 둘러싼 뼈대가 아래 탭(t5)일 때 카드. */
export type DataTableLayout = "table" | "cards";

export interface DataTableProps<R extends Row = Row> {
  readonly caption: string;
  readonly columns: readonly Column<R>[];
  readonly page: ListPage<R>;
  /** core.yaml `sort` 값(`status`, `-starts_at`). */
  readonly sort?: string;
  readonly onSort?: (sort: string) => void;
  readonly onPage?: (page: number) => void;
  readonly selected?: ReadonlySet<Row["id"]>;
  readonly onSelectedChange?: (next: ReadonlySet<Row["id"]>) => void;
  readonly hidden?: ReadonlySet<string>;
  readonly onHiddenChange?: (next: ReadonlySet<string>) => void;
  readonly rowHref?: (row: R) => string;
  readonly link?: LinkComponent;
  readonly strings?: Partial<DataTableStrings>;
  readonly layout?: DataTableLayout;
}

function text<R extends Row>(column: Column<R>, row: R): ReactNode {
  const value = row[column.key];
  if (column.badge && typeof value === "string") {
    const badge = column.badge[value];
    return <StatusBadge label={badge?.label ?? value} tone={badge?.tone ?? "none"} />;
  }
  if (column.format) return column.format(value, row);
  if (value === null || value === undefined) return "";
  return typeof value === "object" ? JSON.stringify(value) : String(value);
}

/**
 * 서버 목록 규약(core.yaml `ListPage`)의 표. 열은 서버가 준 키만 그린다 —
 * 읽을 수 없는 필드는 응답에 키가 없으므로 열도 없다(클라이언트에서 가리지 않는다).
 */
export function DataTable<R extends Row = Row>(props: DataTableProps<R>) {
  const s = { ...DEFAULT_TABLE_STRINGS, ...props.strings };
  const { page, selected, onSelectedChange, hidden } = props;
  const served = new Set(page.items.flatMap((row) => Object.keys(row)));
  const offered = props.columns.filter((c) => served.has(c.key));
  const columns = offered.filter((c) => !hidden?.has(c.key));
  const pages = Math.max(1, Math.ceil(page.total / page.page_size));
  const ids = page.items.map((r) => r.id);
  const allOn = ids.length > 0 && ids.every((id) => selected?.has(id));

  const toggle = (id: Row["id"]) => {
    if (!onSelectedChange) return;
    const next = new Set(selected);
    if (next.has(id)) next.delete(id);
    else next.add(id);
    onSelectedChange(next);
  };
  const sortOf = (key: string): "ascending" | "descending" | undefined =>
    props.sort === key ? "ascending" : props.sort === `-${key}` ? "descending" : undefined;
  const Link = props.link;
  const shell = useKitShell();
  const layout = props.layout ?? (shell === "bottom-tabs" ? "cards" : "table");
  const first = (c: Column<R>, row: R): ReactNode =>
    props.rowHref && Link ? (
      <Link href={props.rowHref(row)} className="text-kit-accent hover:underline">
        {text(c, row) || String(row.id)}
      </Link>
    ) : (
      text(c, row)
    );

  if (page.items.length === 0) {
    return (
      <output className="block rounded-kit bg-kit-surface p-8 text-center text-kit-muted shadow-kit">
        {s.empty}
      </output>
    );
  }

  const pager = (
    <nav
      aria-label={props.caption}
      className="flex items-center justify-between gap-2 px-3 py-2 text-kit-muted"
    >
      <span>{s.summary(page.total, page.page, pages)}</span>
      {props.onPage ? (
        <span className="flex gap-1">
          <button
            type="button"
            disabled={page.page <= 1}
            onClick={() => props.onPage?.(page.page - 1)}
            className="rounded-kit border border-kit-line px-3 py-1 disabled:opacity-40"
          >
            {s.prev}
          </button>
          <button
            type="button"
            disabled={page.page >= pages}
            onClick={() => props.onPage?.(page.page + 1)}
            className="rounded-kit border border-kit-line px-3 py-1 disabled:opacity-40"
          >
            {s.next}
          </button>
        </span>
      ) : null}
    </nav>
  );

  const columnMenu = props.onHiddenChange ? (
    <details className="relative">
      <summary className="cursor-pointer list-none px-2 py-1 text-kit-muted">{s.columns}</summary>
      <fieldset className="absolute right-0 z-10 mt-1 min-w-40 rounded-kit border border-kit-line bg-kit-surface p-2 shadow-kit">
        <legend className="sr-only">{s.columns}</legend>
        {offered.map((c) => (
          <label key={c.key} className="flex items-center gap-2 py-1">
            <input
              type="checkbox"
              checked={!hidden?.has(c.key)}
              onChange={() => {
                const next = new Set(hidden);
                if (next.has(c.key)) next.delete(c.key);
                else next.add(c.key);
                props.onHiddenChange?.(next);
              }}
            />
            {c.label}
          </label>
        ))}
      </fieldset>
    </details>
  ) : null;

  if (layout === "cards") {
    // 카드도 표 의미(role=table·row·cell)를 지킨다. 칸 차례는 숨긴 머리줄과 같다:
    // 제목(첫 열) → 배지 열 → 나머지 열.
    const [head, ...rest] = columns;
    const badges = rest.filter((c) => c.badge);
    const others = rest.filter((c) => !c.badge);
    const ordered = head ? [head, ...badges, ...others] : [];
    const sortable = offered.filter((c) => c.sortable);
    return (
      <div className="flex flex-col gap-3">
        {onSelectedChange || columnMenu || (props.onSort && sortable.length) ? (
          <div className="flex flex-wrap items-center justify-between gap-2 px-1">
            {onSelectedChange ? (
              <label className="flex min-h-touch items-center gap-2">
                <input
                  type="checkbox"
                  aria-label={s.selectAll}
                  checked={allOn}
                  onChange={() => onSelectedChange(allOn ? new Set() : new Set(ids))}
                />
                <span aria-hidden="true">{s.selectAll}</span>
              </label>
            ) : null}
            <span className="ml-auto flex items-center gap-2">
              {props.onSort && sortable.length ? (
                <label className="flex items-center gap-2 text-kit-muted">
                  {s.sort}
                  <select
                    value={props.sort ?? ""}
                    onChange={(e) => props.onSort?.(e.target.value)}
                    className="min-h-touch rounded-kit border border-kit-line bg-kit-surface px-2 text-kit-fg"
                  >
                    {props.sort && !sortable.some((c) => sortOf(c.key)) ? (
                      <option value={props.sort}>{props.sort}</option>
                    ) : null}
                    {props.sort ? null : <option value="">-</option>}
                    {sortable.flatMap((c) => [
                      <option key={c.key} value={c.key}>
                        {s.sortOption(c.label, false)}
                      </option>,
                      <option key={`-${c.key}`} value={`-${c.key}`}>
                        {s.sortOption(c.label, true)}
                      </option>,
                    ])}
                  </select>
                </label>
              ) : null}
              {columnMenu}
            </span>
          </div>
        ) : null}
        {/* 카드도 표 요소 그대로(머리줄은 화면 밖) — 칸 차례: 선택 → 제목(첫 열) → 배지 → 나머지. */}
        <table className="block w-full text-left">
          <caption className="sr-only">{props.caption}</caption>
          <thead className="sr-only">
            <tr>
              {onSelectedChange ? <th scope="col">{s.selectAll}</th> : null}
              {ordered.map((c) => (
                <th key={c.key} scope="col" aria-sort={sortOf(c.key)}>
                  {c.label}
                </th>
              ))}
            </tr>
          </thead>
          <tbody className="flex flex-col gap-3">
            {page.items.map((row) => (
              <tr
                key={String(row.id)}
                className={`relative block rounded-kit border border-kit-line bg-kit-surface py-4 pr-4 shadow-kit ${onSelectedChange ? "pl-12" : "pl-4"}`}
              >
                {onSelectedChange ? (
                  <td className="absolute left-4 top-4 flex h-6 items-center">
                    <input
                      type="checkbox"
                      aria-label={s.selectRow(row.id)}
                      checked={selected?.has(row.id) ?? false}
                      onChange={() => toggle(row.id)}
                    />
                  </td>
                ) : null}
                {head ? (
                  <td className={`block min-h-6 font-semibold ${badges.length ? "pr-20" : ""}`}>
                    {first(head, row)}
                  </td>
                ) : null}
                {badges.map((c, i) => (
                  <td key={c.key} className="absolute right-4" style={{ top: `${16 + i * 28}px` }}>
                    {text(c, row)}
                  </td>
                ))}
                {others.map((c, i) => {
                  const value = text(c, row);
                  // 앞에 보이는 값이 있을 때만 사이점을 둔다(빈 칸 뒤 「·」 없음).
                  const before = others.slice(0, i).some((o) => text(o, row) !== "");
                  return (
                    <td key={c.key} className="inline text-sm text-kit-muted">
                      {before && value !== "" ? (
                        <span aria-hidden="true" className="mx-1.5">
                          ·
                        </span>
                      ) : null}
                      <span className="sr-only">{c.label} </span>
                      {value}
                    </td>
                  );
                })}
              </tr>
            ))}
          </tbody>
        </table>
        <div className="rounded-kit bg-kit-surface shadow-kit">{pager}</div>
      </div>
    );
  }

  return (
    <div className="rounded-kit bg-kit-surface shadow-kit">
      {columnMenu ? (
        <div className="flex justify-end border-b border-kit-line px-3 py-1">{columnMenu}</div>
      ) : null}
      <div className="overflow-x-auto">
        <table className="w-full border-collapse text-left text-kit">
          <caption className="sr-only">{props.caption}</caption>
          <thead>
            <tr className="h-kit-row border-b border-kit-line text-kit-muted">
              {onSelectedChange ? (
                <th scope="col" className="w-10 px-3">
                  <input
                    type="checkbox"
                    aria-label={s.selectAll}
                    checked={allOn}
                    onChange={() => onSelectedChange(allOn ? new Set() : new Set(ids))}
                  />
                </th>
              ) : null}
              {columns.map((c) => (
                <th
                  key={c.key}
                  scope="col"
                  aria-sort={sortOf(c.key)}
                  className="whitespace-nowrap px-3 font-medium"
                >
                  {c.sortable && props.onSort ? (
                    <button
                      type="button"
                      className="inline-flex items-center gap-1"
                      onClick={() => props.onSort?.(props.sort === c.key ? `-${c.key}` : c.key)}
                    >
                      {c.label}
                      <span aria-hidden="true">
                        {sortOf(c.key) === "ascending"
                          ? "▲"
                          : sortOf(c.key) === "descending"
                            ? "▼"
                            : ""}
                      </span>
                    </button>
                  ) : (
                    c.label
                  )}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {page.items.map((row) => (
              <tr
                key={String(row.id)}
                className="h-kit-row border-b border-kit-line last:border-b-0"
              >
                {onSelectedChange ? (
                  <td className="px-3">
                    <input
                      type="checkbox"
                      aria-label={s.selectRow(row.id)}
                      checked={selected?.has(row.id) ?? false}
                      onChange={() => toggle(row.id)}
                    />
                  </td>
                ) : null}
                {columns.map((c, i) => (
                  <td key={c.key} className="whitespace-nowrap px-3">
                    {i === 0 ? first(c, row) : text(c, row)}
                  </td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {pager}
    </div>
  );
}

export function BulkBar({
  count,
  children,
  label = (n: number) => `${n}건 선택`,
}: {
  count: number;
  children: ReactNode;
  label?: (n: number) => string;
}) {
  if (count === 0) return null;
  return (
    <div
      role="toolbar"
      aria-label={label(count)}
      className="flex items-center gap-3 rounded-kit bg-kit-accent-soft px-3 py-2"
    >
      <span className="font-medium">{label(count)}</span>
      {children}
    </div>
  );
}
