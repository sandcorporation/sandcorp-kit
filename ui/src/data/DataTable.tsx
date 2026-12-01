import type { ReactNode } from "react";
import type { ListPage, Row } from "../client/client.js";
import type { LinkComponent } from "../shell/AppShell.js";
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
}

export const DEFAULT_TABLE_STRINGS: DataTableStrings = {
  empty: "결과가 없습니다",
  selectAll: "모두 선택",
  selectRow: (id) => `${id} 선택`,
  columns: "열",
  prev: "이전",
  next: "다음",
  summary: (total, page, pages) => `총 ${total.toLocaleString("ko-KR")}건 · ${page}/${pages}쪽`,
};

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

  if (page.items.length === 0) {
    return (
      <output className="block rounded-kit bg-kit-surface p-8 text-center text-kit-muted shadow-kit">
        {s.empty}
      </output>
    );
  }

  return (
    <div className="rounded-kit bg-kit-surface shadow-kit">
      {props.onHiddenChange ? (
        <div className="flex justify-end border-b border-kit-line px-3 py-1">
          <details className="relative">
            <summary className="cursor-pointer list-none px-2 py-1 text-kit-muted">
              {s.columns}
            </summary>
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
        </div>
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
                    {i === 0 && props.rowHref && Link ? (
                      <Link href={props.rowHref(row)} className="text-kit-accent hover:underline">
                        {text(c, row) || String(row.id)}
                      </Link>
                    ) : (
                      text(c, row)
                    )}
                  </td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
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
