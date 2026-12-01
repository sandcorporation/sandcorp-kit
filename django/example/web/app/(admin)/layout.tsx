"use client";

import { AppShell, type LinkProps } from "@sandcorp-kit/ui";
import NextLink from "next/link";
import { usePathname, useRouter } from "next/navigation";
import { type ReactNode, useEffect, useState } from "react";
import { MENU } from "@/lib/menu";
import { fetchMe, HttpError, logout, type Me } from "@/lib/session";
import { useTheme } from "../theme-context";

function Link({ href, children, ...rest }: LinkProps) {
  return (
    <NextLink href={href} {...rest}>
      {children}
    </NextLink>
  );
}

export default function AdminLayout({ children }: { children: ReactNode }) {
  const theme = useTheme();
  const pathname = usePathname();
  const router = useRouter();
  const [me, setMe] = useState<Me | null>(null);

  useEffect(() => {
    let live = true;
    fetchMe()
      .then((value) => live && setMe(value))
      .catch((error: unknown) => {
        if (error instanceof HttpError && error.status === 401) {
          router.replace(`/login?next=${encodeURIComponent(pathname)}`);
        }
      });
    return () => {
      live = false;
    };
  }, [pathname, router]);

  if (me === null) return null;

  const signOut = async () => {
    await logout();
    router.replace("/login");
  };

  return (
    <AppShell
      theme={theme}
      brand="한빛수학학원"
      menu={MENU}
      scopes={me.scopes}
      currentPath={pathname}
      link={Link}
      onNavigate={(href) => router.push(href)}
      actions={
        <button
          type="button"
          onClick={signOut}
          className="rounded-kit border border-kit-line px-3 py-1 text-kit-fg"
        >
          로그아웃
        </button>
      }
    >
      {children}
    </AppShell>
  );
}
