"use client";

import { useEffect, useState } from "react";

export type DemoAccount = { username: string; label: string; button: string };
export type DemoStatus = {
  public: boolean;
  next_reset_at?: string;
  visitor_expires_at?: string | null;
  accounts?: DemoAccount[];
  password?: string;
};

/** 공개 데모(K33)의 머리띠·체험 계정 값. 공개 모드가 아니면 `public: false` 다. */
export function useDemoStatus(refreshKey = ""): DemoStatus | null {
  const [status, setStatus] = useState<DemoStatus | null>(null);
  useEffect(() => {
    let live = true;
    fetch(`/api/demo/status?at=${encodeURIComponent(refreshKey)}`, { credentials: "same-origin" })
      .then((response) => (response.ok ? (response.json() as Promise<DemoStatus>) : null))
      .then((body) => {
        if (live) setStatus(body);
      })
      .catch(() => undefined);
    return () => {
      live = false;
    };
  }, [refreshKey]);
  return status;
}

const KST = new Intl.DateTimeFormat("ko-KR", {
  timeZone: "Asia/Seoul",
  month: "numeric",
  day: "numeric",
  hour: "2-digit",
  minute: "2-digit",
  hour12: false,
});

/** 서울 시각 글자. 읽을 수 없는 값이면 빈 글자(부르는 쪽이 칸을 숨긴다). */
export function kstText(iso: string): string {
  const at = new Date(iso);
  return Number.isNaN(at.getTime()) ? "" : KST.format(at);
}
