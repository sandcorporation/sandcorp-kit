/** AI 추천 다음 행동(M8) — 서버가 준 후보만 그리고, 고르면 제안(승인 대기)을 만든다. */
import { AiBadge } from "../data/StatusBadge.js";

export interface NextAction {
  readonly key: string;
  readonly label: string;
  readonly reason?: string;
}

export function NextActionBox({
  title = "AI 추천 다음 행동",
  actions,
  onPropose,
  busy = false,
  done = "",
  error = "",
  propose = "초안 만들기",
}: {
  title?: string;
  actions: readonly NextAction[];
  onPropose: (action: NextAction) => void;
  busy?: boolean;
  done?: string;
  error?: string;
  propose?: string;
}) {
  if (actions.length === 0 && !done && !error) return null;
  return (
    <section
      aria-label={title}
      className="flex flex-col gap-2 rounded-kit border border-kit-line bg-kit-accent-soft p-4"
    >
      <h2 className="flex items-center gap-2 font-semibold">
        {title}
        <AiBadge label="AI" />
      </h2>
      <ul className="flex flex-col gap-2">
        {actions.map((action) => (
          <li key={action.key} className="flex flex-wrap items-center justify-between gap-2">
            <span className="flex flex-col">
              <span>{action.label}</span>
              {action.reason ? (
                <span className="text-sm text-kit-muted">{action.reason}</span>
              ) : null}
            </span>
            <button
              type="button"
              disabled={busy}
              onClick={() => onPropose(action)}
              className="rounded-kit bg-kit-accent px-3 py-1 text-sm text-kit-on-accent disabled:opacity-50"
            >
              {propose}
            </button>
          </li>
        ))}
      </ul>
      {done ? <output className="block text-sm">{done}</output> : null}
      {error ? (
        <p role="alert" className="text-sm text-kit-bad">
          {error}
        </p>
      ) : null}
    </section>
  );
}
