/** 대시보드 조각(M8) — 숫자 타일·추이 차트(인라인 SVG)·할 일·AI 요약. 서버 값은 모두 글자로 그린다. */
import { type ReactNode, useEffect, useRef, useState } from "react";
import { AiBadge, StatusBadge, type Tone } from "../data/StatusBadge.js";
import { sameOriginPath } from "../nav/redirect.js";
import type { LinkComponent } from "../shell/AppShell.js";

export interface Stat {
  readonly key: string;
  readonly label: string;
  readonly value: number;
  readonly unit?: string;
}

export function StatTile({ stat, hint }: { stat: Stat; hint?: ReactNode }) {
  return (
    <section
      aria-label={stat.label}
      className="flex flex-col gap-1 rounded-kit border border-kit-line bg-kit-surface p-4 shadow-kit"
    >
      <h2 className="text-sm text-kit-muted">{stat.label}</h2>
      <p className="text-2xl font-semibold tabular-nums text-kit-fg">
        {stat.value.toLocaleString("ko-KR")}
        {stat.unit ? <span className="ml-1 text-sm font-normal">{stat.unit}</span> : null}
      </p>
      {hint ? <p className="text-xs text-kit-muted">{hint}</p> : null}
    </section>
  );
}

export interface TrendPoint {
  readonly date: string;
  readonly value: number;
}

const W = 640;
const H = 200;
// 축 글자는 화면 px 그대로(그림을 폭에 맞춰 다시 그리므로 줄지 않는다).
const FONT = 12;
const PAD = { top: 12, right: 12, bottom: 26 };

/** 상자 안쪽 폭(px). 처음과 서버 그리기는 `fallback`, 붙은 뒤에는 실제 폭을 따라간다. */
function useWidth(fallback: number) {
  const ref = useRef<HTMLDivElement>(null);
  const [width, setWidth] = useState(fallback);
  useEffect(() => {
    const el = ref.current;
    if (!el) return undefined;
    const measure = () => {
      const w = Math.floor(el.clientWidth);
      if (w > 0) setWidth(w);
    };
    measure();
    if (typeof ResizeObserver === "undefined") return undefined;
    const observer = new ResizeObserver(measure);
    observer.observe(el);
    return () => observer.disconnect();
  }, []);
  return [ref, width] as const;
}

/** 날짜별 값 한 줄. 선은 포인트 색 하나, 눈금·면은 회색(시안 「색 절제」). 폭에 맞춰 다시 그린다. */
export function TrendChart({
  title,
  points,
  empty = "자료가 없습니다",
}: {
  title: string;
  points: readonly TrendPoint[];
  empty?: string;
}) {
  const [box, width] = useWidth(W);
  const max = Math.max(1, ...points.map((p) => p.value));
  // 왼쪽 여백은 가장 긴 눈금 글자 폭만큼.
  const left = 8 + Math.ceil(FONT * 0.62 * String(max).length);
  const innerW = Math.max(1, width - left - PAD.right);
  const innerH = H - PAD.top - PAD.bottom;
  const x = (i: number) => left + (points.length > 1 ? (innerW * i) / (points.length - 1) : 0);
  const y = (v: number) => PAD.top + innerH - (innerH * v) / max;
  const line = points.map((p, i) => `${x(i).toFixed(1)},${y(p.value).toFixed(1)}`).join(" ");
  const area = points.length
    ? `${x(0).toFixed(1)},${y(0).toFixed(1)} ${line} ${x(points.length - 1).toFixed(1)},${y(0).toFixed(1)}`
    : "";
  const ticks = points.length
    ? [0, Math.floor((points.length - 1) / 2), points.length - 1].filter(
        (v, i, all) => all.indexOf(v) === i,
      )
    : [];
  const total = points.reduce((sum, p) => sum + p.value, 0);
  return (
    <section className="flex flex-col gap-2 rounded-kit border border-kit-line bg-kit-surface p-4 shadow-kit">
      <h2 className="font-semibold">{title}</h2>
      {points.length === 0 ? (
        <p className="text-kit-muted">{empty}</p>
      ) : (
        <div ref={box} className="min-w-0">
          <svg
            width={width}
            height={H}
            viewBox={`0 0 ${width} ${H}`}
            role="img"
            aria-label={`${title} ${points[0]?.date}~${points[points.length - 1]?.date} 합계 ${total}`}
            className="block max-w-full"
          >
            {[0, 0.5, 1].map((f) => (
              <g key={f}>
                <line
                  x1={left}
                  x2={width - PAD.right}
                  y1={y(max * f)}
                  y2={y(max * f)}
                  className="stroke-kit-line"
                  strokeWidth={1}
                />
                <text
                  x={left - 6}
                  y={y(max * f) + 4}
                  textAnchor="end"
                  className="fill-kit-muted"
                  fontSize={FONT}
                >
                  {Math.round(max * f)}
                </text>
              </g>
            ))}
            <polygon points={area} className="fill-kit-bg" />
            <polyline
              points={line}
              fill="none"
              className="stroke-kit-accent"
              strokeWidth={2}
              strokeLinejoin="round"
            />
            {ticks.map((i) => (
              <text
                key={i}
                x={x(i)}
                y={H - 8}
                // 양 끝 날짜는 안쪽으로 붙여 그림 밖으로 잘리지 않게 한다.
                textAnchor={i === 0 ? "start" : i === points.length - 1 ? "end" : "middle"}
                className="fill-kit-muted"
                fontSize={FONT}
              >
                {points[i]?.date.slice(5)}
              </text>
            ))}
          </svg>
        </div>
      )}
    </section>
  );
}

export interface Task {
  readonly key: string;
  readonly label: string;
  readonly detail?: string;
  readonly tone?: Tone;
  readonly href?: string;
}

export function TaskList({
  title,
  items,
  link: Link,
  empty = "할 일이 없습니다",
}: {
  title: string;
  items: readonly Task[];
  link?: LinkComponent;
  empty?: string;
}) {
  return (
    <section className="flex flex-col rounded-kit border border-kit-line bg-kit-surface shadow-kit">
      <h2 className="border-b border-kit-line p-4 font-semibold">{title}</h2>
      {items.length === 0 ? (
        <p className="p-4 text-kit-muted">{empty}</p>
      ) : (
        <ul>
          {items.map((task) => {
            // 서버가 준 링크는 같은 출처의 길일 때만 잇는다.
            const href = sameOriginPath(task.href, "");
            return (
              <li
                key={task.key}
                className="flex flex-col gap-1 border-b border-kit-line p-4 last:border-b-0"
              >
                <span className="flex items-center gap-2">
                  <StatusBadge label={task.label} tone={task.tone ?? "none"} />
                  {href && Link ? (
                    <Link href={href} className="text-sm text-kit-accent">
                      보기
                    </Link>
                  ) : null}
                </span>
                {task.detail ? <span className="text-sm text-kit-muted">{task.detail}</span> : null}
              </li>
            );
          })}
        </ul>
      )}
    </section>
  );
}

export interface AiSummary {
  readonly text: string;
  readonly created_at?: string;
}

export interface AiSummaryStrings {
  readonly title: string;
  readonly create: string;
  readonly empty: string;
}

/** AI 요약 카드 — 글은 「AI 초안」 배지와 함께. 만들기 버튼은 `onCreate` 를 줄 때만. */
export function AiSummaryCard({
  summary,
  onCreate,
  busy = false,
  error = "",
  strings,
}: {
  summary: AiSummary | null;
  onCreate?: () => void;
  busy?: boolean;
  error?: string;
  strings?: Partial<AiSummaryStrings>;
}) {
  const s = { title: "AI 요약", create: "요약 만들기", empty: "오늘 요약이 없습니다", ...strings };
  return (
    <section className="flex flex-col gap-2 rounded-kit border border-kit-line bg-kit-surface p-4 shadow-kit">
      <div className="flex items-center justify-between gap-2">
        <h2 className="flex items-center gap-2 font-semibold">
          {s.title}
          {summary ? <AiBadge /> : null}
        </h2>
        {onCreate ? (
          <button
            type="button"
            disabled={busy}
            onClick={onCreate}
            className="rounded-kit border border-kit-line px-3 py-1 text-sm disabled:opacity-50"
          >
            {s.create}
          </button>
        ) : null}
      </div>
      {summary ? (
        <p data-ai-draft="true" className="whitespace-pre-line text-sm">
          {summary.text}
        </p>
      ) : (
        <p className="text-sm text-kit-muted">{s.empty}</p>
      )}
      {error ? (
        <p role="alert" className="text-sm text-kit-bad">
          {error}
        </p>
      ) : null}
    </section>
  );
}
