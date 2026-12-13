"use client";

import {
  AppShell,
  KitApiError,
  type LinkProps,
  type Me,
  type MenuItem,
  sameOriginPath,
} from "@sandcorp-kit/ui";
import NextLink from "next/link";
import { usePathname, useRouter } from "next/navigation";
import { type ReactNode, useEffect, useState } from "react";
import { useTheme } from "@/app/theme-context";
import { kit, MeContext } from "@/lib/kit";

function Link({ href, children, ...rest }: LinkProps) {
  return (
    <NextLink href={href} {...rest}>
      {children}
    </NextLink>
  );
}

export default function Shell({
  menu,
  children,
}: {
  menu: readonly MenuItem[];
  children: ReactNode;
}) {
  const theme = useTheme();
  const pathname = usePathname();
  const router = useRouter();
  const [me, setMe] = useState<Me | null>(null);

  useEffect(() => {
    let live = true;
    kit
      .me()
      .then((value) => live && setMe(value))
      .catch((error: unknown) => {
        if (error instanceof KitApiError && error.status === 401) {
          router.replace(`/login?next=${encodeURIComponent(pathname)}`);
        }
      });
    return () => {
      live = false;
    };
  }, [pathname, router]);

  if (me === null) return null;

  const signOut = async () => {
    const endSessionUrl = await kit.logout();
    if (endSessionUrl) window.location.assign(endSessionUrl);
    else router.replace("/login");
  };

  return (
    <AppShell
      theme={theme}
      brand="한빛수학학원"
      menu={menu}
      scopes={me.scopes}
      currentPath={pathname}
      link={Link}
      onNavigate={(href) => router.push(sameOriginPath(href))}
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
      <MeContext.Provider value={me}>{children}</MeContext.Provider>
    </AppShell>
  );
}
