import "@sandcorp-kit/ui/styles.css";
import "./globals.css";
import type { Metadata } from "next";
import type { ReactNode } from "react";
import { demoTheme } from "@/lib/theme";
import { DemoBanner } from "./demo-banner";
import { ThemeProvider } from "./theme-context";

export const metadata: Metadata = {
  title: "한빛수학학원 관리",
  // 공개 데모는 검색 색인에서 뺀다(K33).
  ...(process.env.DEMO_PUBLIC === "1" ? { robots: { index: false, follow: false } } : {}),
};
// `KIT_THEME` 를 빌드 때가 아니라 요청 때 읽는다.
export const dynamic = "force-dynamic";

export default function RootLayout({ children }: { children: ReactNode }) {
  const theme = demoTheme();
  return (
    <html lang="ko">
      <body data-kit-theme={theme} className="kit-root font-kit">
        <ThemeProvider theme={theme}>
          <DemoBanner />
          {children}
        </ThemeProvider>
      </body>
    </html>
  );
}
