import type { ReactNode } from "react";
import { MENU } from "@/lib/menu";
import Shell from "@/lib/Shell";

export default function AdminLayout({ children }: { children: ReactNode }) {
  return <Shell menu={MENU}>{children}</Shell>;
}
