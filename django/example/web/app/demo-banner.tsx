"use client";

import { usePathname } from "next/navigation";
import { kstText, useDemoStatus } from "@/lib/demo";

/** 공개 데모의 머리띠 — 가짜 데이터·다음 초기화 시각. 공개 모드가 아니면 아무것도 그리지 않는다. */
export function DemoBanner() {
  // 길이 바뀔 때마다(로그인 뒤 이동 포함) 다시 읽어 내 체험 공간 만료가 따라온다.
  const pathname = usePathname();
  const status = useDemoStatus(pathname);
  if (!status?.public || !status.next_reset_at) return null;
  // 방문자 쿠키는 로그아웃 뒤에도 남아 상태가 만료 시각을 계속 준다 — 로그인 화면에서는 내 공간 칸을 숨긴다.
  // 체험 공간이 없거나(만료) 시각을 읽을 수 없어도 숨긴다.
  const signedOut = pathname.startsWith("/login");
  const expires = !signedOut && status.visitor_expires_at ? kstText(status.visitor_expires_at) : "";
  return (
    <output
      data-testid="demo-banner"
      className="flex flex-wrap justify-center gap-x-4 bg-kit-accent px-4 py-1 text-sm text-kit-on-accent"
    >
      <span>공개 체험 · 가짜 데이터</span>
      <span>
        다음 초기화 <time dateTime={status.next_reset_at}>{kstText(status.next_reset_at)}</time>
      </span>
      {expires && (
        <span>
          내 체험 공간 <time dateTime={status.visitor_expires_at ?? undefined}>{expires}</time>까지
        </span>
      )}
    </output>
  );
}
