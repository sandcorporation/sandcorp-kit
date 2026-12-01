"use client";

import {
  type AiConnection,
  type AiProposal,
  type AiRule,
  ConnectionList,
  hasScope,
  KitApiError,
  RuleCard,
  RunLog,
  type RunTab,
  useLatestGate,
} from "@sandcorp-kit/ui";
import { type FormEvent, useCallback, useEffect, useState } from "react";
import { kit, useMe } from "@/lib/kit";

const message = (e: unknown) => (e instanceof KitApiError ? e.message : String(e));

export default function AutomationPage() {
  const me = useMe();
  const canManage = hasScope(me.scopes, "ai.manage");
  const canApprove = hasScope(me.scopes, "ai.approve");
  const [rules, setRules] = useState<readonly AiRule[]>([]);
  const [connections, setConnections] = useState<readonly AiConnection[]>([]);
  const [runs, setRuns] = useState<readonly AiProposal[] | null>(null);
  const [tab, setTab] = useState<RunTab>("all");
  const [error, setError] = useState("");
  const [ruleError, setRuleError] = useState<Readonly<Record<number, string>>>({});
  const [notice, setNotice] = useState("");
  const [reauth, setReauth] = useState<(() => Promise<void>) | null>(null);
  const [password, setPassword] = useState("");

  // 켜고 끄기·승인 뒤 다시 읽기가 겹치면 늦게 온 옛 목록이 새 목록을 덮는다 — 마지막 것만.
  const gate = useLatestGate();
  const load = useCallback(async () => {
    const current = gate();
    try {
      const [r, c] = await Promise.all([
        kit.get<{ data: AiRule[] }>("/kit/ai/rules"),
        kit.get<{ data: AiConnection[] }>("/kit/ai/connections"),
      ]);
      if (!current()) return;
      setRules(r.data);
      setConnections(c.data);
      setError("");
    } catch (e) {
      if (current()) setError(message(e));
    }
    if (canApprove) {
      try {
        const got = (await kit.get<{ data: AiProposal[] }>("/kit/ai/proposals")).data;
        if (current()) setRuns(got);
      } catch (e) {
        if (current()) setError(message(e));
      }
    }
  }, [canApprove, gate]);
  useEffect(() => {
    void load();
  }, [load]);

  // 승인·반려·auto 올리기는 최근 인증이 필요하다 — 401 reauth_required 면 비밀번호를 받아 다시 한다.
  const guarded = async (run: () => Promise<void>) => {
    try {
      await run();
      await load();
    } catch (e) {
      if (e instanceof KitApiError && e.error === "reauth_required") {
        setReauth(() => run);
        return;
      }
      setNotice(message(e));
      await load();
    }
  };
  const submitReauth = async (event: FormEvent) => {
    event.preventDefault();
    const retry = reauth;
    try {
      await kit.post("/kit/auth/reauth/", { password });
      setReauth(null);
      setPassword("");
      if (retry) await guarded(retry);
    } catch (e) {
      setNotice(message(e));
    }
  };

  const toggle = (rule: AiRule) => async (enabled: boolean) => {
    try {
      await kit.patch(`/kit/ai/rules/${rule.id}`, { enabled, version: rule.version });
      setRuleError((all) => ({ ...all, [rule.id]: "" }));
      await load();
    } catch (e) {
      setRuleError((all) => ({ ...all, [rule.id]: message(e) }));
    }
  };

  return (
    <section className="flex flex-col gap-4">
      <div className="flex flex-wrap items-baseline gap-3">
        <h1 className="text-lg font-semibold">AI 자동화</h1>
        <span className="text-sm text-kit-muted">
          규칙 {rules.length}개 · 최근 7일 실행 {rules.reduce((n, r) => n + (r.runs_7d ?? 0), 0)}회
        </span>
      </div>
      {error ? (
        <p role="alert" className="text-kit-bad">
          {error}
        </p>
      ) : null}
      {notice ? <output className="block text-kit-bad">{notice}</output> : null}
      {reauth ? (
        <form onSubmit={submitReauth} className="flex flex-wrap items-center gap-2">
          <label className="flex items-center gap-2">
            비밀번호 다시 확인
            <input
              type="password"
              required
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              className="rounded-kit border border-kit-line bg-kit-surface px-2"
            />
          </label>
          <button type="submit" className="rounded-kit bg-kit-accent px-3 py-1 text-kit-on-accent">
            확인
          </button>
        </form>
      ) : null}
      <div className="grid gap-4 lg:grid-cols-[minmax(0,2fr)_minmax(0,1fr)]">
        <div className="flex min-w-0 flex-col gap-4">
          <div className="grid gap-4 md:grid-cols-2">
            {rules.map((rule) => (
              <RuleCard
                key={`${rule.id}:${rule.version}`}
                rule={rule}
                error={ruleError[rule.id] ?? ""}
                {...(canManage ? { onToggle: toggle(rule) } : {})}
              />
            ))}
          </div>
          {runs ? (
            <RunLog
              title="실행 기록"
              items={runs}
              tab={tab}
              onTab={setTab}
              onApprove={(item, draft) =>
                guarded(async () => {
                  const done = await kit.post<AiProposal>(`/kit/ai/proposals/${item.id}/approve`, {
                    version: item.version,
                    ...(draft === undefined ? {} : { draft_text: draft }),
                  });
                  setNotice(done.status === "failed" ? (done.failure ?? "실패") : "");
                })
              }
              onReject={(item, note) =>
                guarded(async () => {
                  await kit.post(`/kit/ai/proposals/${item.id}/reject`, {
                    note,
                    version: item.version,
                  });
                  setNotice("");
                })
              }
            />
          ) : null}
        </div>
        <ConnectionList title="연결된 도구" items={connections} />
      </div>
    </section>
  );
}
