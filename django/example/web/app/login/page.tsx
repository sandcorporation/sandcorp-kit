"use client";

import { KitApiError } from "@sandcorp-kit/ui";
import { useRouter, useSearchParams } from "next/navigation";
import { type FormEvent, Suspense, useState } from "react";
import { kit } from "@/lib/kit";

const MESSAGES: Record<string, string> = {
  invalid_credentials: "아이디 또는 비밀번호가 맞지 않습니다",
  rate_limited: "잠시 뒤 다시 시도하세요",
};

function LoginForm() {
  const router = useRouter();
  const next = useSearchParams().get("next");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const submit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    setBusy(true);
    setError(null);
    try {
      await kit.login(String(form.get("username") ?? ""), String(form.get("password") ?? ""));
      // 같은 출처 안의 길만 따른다.
      router.replace(next?.startsWith("/") && !next.startsWith("//") ? next : "/");
    } catch (e) {
      const code = e instanceof KitApiError ? e.error : "";
      setError(MESSAGES[code] ?? "로그인하지 못했습니다");
      setBusy(false);
    }
  };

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
        className="min-h-kit-row rounded-kit bg-kit-accent font-semibold text-kit-surface"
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
