import type { ReactNode } from "react";
import { SHOP_MENU } from "@/lib/menu";
import Shell from "@/lib/Shell";

export default function ShopLayout({ children }: { children: ReactNode }) {
  return <Shell menu={SHOP_MENU}>{children}</Shell>;
}
