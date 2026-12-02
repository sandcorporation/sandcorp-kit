"use client";

import { KitApiError, sameOriginPath } from "@sandcorp-kit/ui";
import { useRouter, useSearchParams } from "next/navigation";
import { type FormEvent, Suspense, useState } from "react";
import { useDemoStatus } from "@/lib/demo";
import { kit } from "@/lib/kit";

const MESSAGES: Record<string, string> = {
  invalid_credentials: "아이디 또는 비밀번호가 맞지 않습니다",
  rate_limited: "잠시 뒤 다시 시도하세요",
  demo_full: "체험 공간이 가득 찼습니다. 잠시 뒤 다시 시도하세요",
  demo_disabled: "공개 체험에서는 쓸 수 없습니다",
};

function LoginForm() {
  const router = useRouter();
  const next = useSearchParams().get("next");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const demo = useDemoStatus();

  const signIn = async (username: string, password: string) => {
    setBusy(true);
    setError(null);
    try {
      await kit.login(username, password);
      router.replace(sameOriginPath(next));
    } catch (e) {
      const code = e instanceof KitApiError ? e.error : "";
      setError(MESSAGES[code] ?? "로그인하지 못했습니다");
      setBusy(false);
    }
  };

  const submit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    await signIn(String(form.get("username") ?? ""), String(form.get("password") ?? ""));
  };

  // 공개 데모는 공용 체험 계정(역할별)으로만 들어온다 — 아이디·비밀번호 입력은 두지 않는다.
  if (demo?.public) {
    return (
      <div className="mx-auto mt-24 flex w-full max-w-sm flex-col gap-3 rounded-kit bg-kit-surface p-6 shadow-kit">
        <h1 className="text-lg font-semibold">한빛수학학원 관리</h1>
        {(demo.accounts ?? []).map((account) => (
          <button
            key={account.username}
            type="button"
            data-testid={`demo-login-${account.username}`}
            disabled={busy}
            onClick={() => signIn(account.username, demo.password ?? "")}
            className="min-h-kit-row rounded-kit bg-kit-accent font-semibold text-kit-on-accent"
          >
            {account.label}으로 체험
          </button>
        ))}
        {error && (
          <p role="alert" className="text-kit-bad">
            {error}
          </p>
        )}
      </div>
    );
  }

  return (
    <form
      onSubmit={submit}
      className="mx-auto mt-24 flex w-full max-w-sm flex-col gap-3 rounded-kit bg-kit-surface p-6 shadow-kit"
    >
      <h1 className="text-lg font-semibold">한빛수학학원 관리</h1>
      <label className="flex flex-col gap-1">
        아이디
        <input
          name="username"
          autoComplete="username"
          required
          className="min-h-kit-row rounded-kit border border-kit-line bg-kit-surface px-3"
        />
      </label>
      <label className="flex flex-col gap-1">
        비밀번호
        <input
          name="password"
          type="password"
          autoComplete="current-password"
          required
          className="min-h-kit-row rounded-kit border border-kit-line bg-kit-surface px-3"
        />
      </label>
      {error && (
        <p role="alert" className="text-kit-bad">
          {error}
        </p>
      )}
      <button
        type="submit"
        disabled={busy}
        className="min-h-kit-row rounded-kit bg-kit-accent font-semibold text-kit-on-accent"
      >
        로그인
      </button>
    </form>
  );
}

export default function LoginPage() {
  return (
    <main className="px-4">
      <Suspense>
        <LoginForm />
      </Suspense>
    </main>
  );
}
