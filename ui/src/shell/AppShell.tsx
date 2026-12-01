import { type ComponentType, createContext, type ReactNode, useContext, useEffect } from "react";
import { sameOriginPath } from "../nav/redirect.js";
import { type ShellVariant, THEMES, type ThemeName } from "../themes/tokens.js";
import { MenuIcon } from "./icons.js";
import { isActive, leaves, type MenuItem, visibleMenu } from "./menu.js";

export interface LinkProps {
  readonly href: string;
  readonly className?: string;
  readonly children: ReactNode;
  readonly "aria-current"?: "page";
  readonly "aria-label"?: string;
  readonly title?: string;
}

/** 라우터 주입 자리 — Next.js 면 `next/link`. 기본은 `<a>`. */
export type LinkComponent = ComponentType<LinkProps>;

const ShellContext = createContext<ShellVariant | null>(null);

/** 둘러싼 `AppShell` 의 뼈대(없으면 null). 조각이 뼈대에 맞춰 모양을 고른다(아래 탭 → 카드 목록). */
export function useKitShell(): ShellVariant | null {
  return useContext(ShellContext);
}

// 아래 탭바 높이. 본문 아래 여백 = 탭바 + safe-area + 1rem(본문 끝이 탭바에 덮이지 않게).
const TABBAR_H = "h-16";
const TABBAR_PAD = "pb-[calc(4rem+env(safe-area-inset-bottom)+1rem)]";

export interface ShellStrings {
  readonly nav: string;
  readonly tabs: string;
}

export const DEFAULT_SHELL_STRINGS: ShellStrings = { nav: "주 메뉴", tabs: "하위 메뉴" };

export interface AppShellProps {
  readonly theme: ThemeName;
  /** 생략하면 테마의 기본 뼈대. */
  readonly variant?: ShellVariant;
  readonly brand: ReactNode;
  readonly menu: readonly MenuItem[];
  /** 서버(`GET /kit/perm/me/`)가 준 실효 스코프. */
  readonly scopes: readonly string[];
  readonly currentPath: string;
  readonly title?: ReactNode;
  readonly actions?: ReactNode;
  readonly link?: LinkComponent;
  /** t4 단축키(Alt+숫자)가 부른다. 생략하면 `location.assign`. */
  readonly onNavigate?: (href: string) => void;
  readonly strings?: Partial<ShellStrings>;
  readonly children?: ReactNode;
}

function Anchor({ href, className, children, title, ...aria }: LinkProps) {
  return (
    <a href={href} className={className} title={title} {...aria}>
      {children}
    </a>
  );
}

function glyph(item: MenuItem, className?: string) {
  return <MenuIcon name={item.icon} className={className} />;
}

interface NavProps {
  readonly items: readonly MenuItem[];
  readonly currentPath: string;
  readonly Link: LinkComponent;
  readonly label: string;
}

const itemBase = "flex items-center gap-2 rounded-kit px-3 min-h-kit-row text-kit";
const activeCls = "bg-kit-accent text-kit-on-accent";
const idleCls = "text-kit-nav-fg hover:bg-kit-line";

function cls(active: boolean, extra = ""): string {
  return `${itemBase} ${active ? activeCls : idleCls} ${extra}`.trim();
}

function current(active: boolean): { "aria-current"?: "page" } {
  return active ? { "aria-current": "page" } : {};
}

function SidebarNav({ items, currentPath, Link, label }: NavProps) {
  return (
    <nav aria-label={label} className="w-56 shrink-0 border-r border-kit-line bg-kit-nav p-3">
      <ul className="flex flex-col gap-1">
        {leaves(items).map((item) => {
          const active = isActive(item, currentPath);
          return (
            <li key={item.key}>
              <Link href={item.href} className={cls(active)} {...current(active)}>
                {item.label}
              </Link>
            </li>
          );
        })}
      </ul>
    </nav>
  );
}

function TopNav({ items, currentPath, Link, label }: NavProps) {
  return (
    <nav aria-label={label} className="flex min-w-0 flex-1 items-center overflow-x-auto py-2">
      <ul className="flex items-center gap-1">
        {leaves(items).map((item) => {
          const active = isActive(item, currentPath);
          return (
            <li key={item.key}>
              <Link
                href={item.href}
                className={`flex h-9 items-center whitespace-nowrap rounded-kit px-3 text-kit ${active ? activeCls : idleCls}`}
                {...current(active)}
              >
                {item.label}
              </Link>
            </li>
          );
        })}
      </ul>
    </nav>
  );
}

function IconBar({ items, currentPath, Link, label }: NavProps) {
  return (
    <nav aria-label={label} className="w-16 shrink-0 border-r border-kit-line bg-kit-nav py-3">
      <ul className="flex flex-col items-center gap-2">
        {leaves(items).map((item) => {
          const active = isActive(item, currentPath);
          return (
            <li key={item.key}>
              <Link
                href={item.href}
                aria-label={item.label}
                title={item.label}
                className={cls(active, "h-11 w-11 justify-center px-0 font-semibold")}
                {...current(active)}
              >
                {glyph(item)}
              </Link>
            </li>
          );
        })}
      </ul>
    </nav>
  );
}

function TreeNav({
  items,
  currentPath,
  Link,
  label,
  shortcuts,
}: NavProps & { readonly shortcuts: ReadonlyMap<string, number> }) {
  const render = (list: readonly MenuItem[], depth: number): ReactNode => (
    <ul className={depth === 0 ? "flex flex-col gap-px" : "ml-3 flex flex-col gap-px"}>
      {list.map((item) => {
        const active = isActive(item, currentPath);
        const n = shortcuts.get(item.key);
        return (
          <li key={item.key}>
            <Link href={item.href} className={cls(active, "justify-between")} {...current(active)}>
              <span className="truncate">{item.label}</span>
              {n !== undefined && (
                <kbd
                  className={`rounded-kit border border-kit-line px-1 text-xs ${active ? "" : "text-kit-muted"}`}
                >
                  Alt+{n}
                </kbd>
              )}
            </Link>
            {item.children?.length ? render(item.children, depth + 1) : null}
          </li>
        );
      })}
    </ul>
  );
  return (
    <nav aria-label={label} className="w-60 shrink-0 border-r border-kit-line bg-kit-nav p-2">
      {render(items, 0)}
    </nav>
  );
}

function TabStrip({ items, currentPath, Link, label }: NavProps) {
  const group = items.find(
    (item) => isActive(item, currentPath) || leaves([item]).some((l) => isActive(l, currentPath)),
  );
  const tabs = group?.children?.length ? group.children : [];
  if (tabs.length === 0) return null;
  return (
    <nav aria-label={label} className="border-b border-kit-line bg-kit-surface px-2">
      <ul className="flex gap-1 overflow-x-auto">
        {tabs.map((item) => {
          const active = isActive(item, currentPath);
          return (
            <li key={item.key}>
              <Link
                href={item.href}
                className={`${itemBase} rounded-none border-b-2 ${active ? "border-kit-accent text-kit-accent" : "border-transparent text-kit-fg"}`}
                {...current(active)}
              >
                {item.label}
              </Link>
            </li>
          );
        })}
      </ul>
    </nav>
  );
}

function BottomTabs({ items, currentPath, Link, label }: NavProps) {
  return (
    <nav
      aria-label={label}
      className="fixed inset-x-0 bottom-0 z-10 border-t border-kit-line bg-kit-nav pb-[env(safe-area-inset-bottom)]"
    >
      <ul className={`flex ${TABBAR_H}`}>
        {leaves(items)
          .slice(0, 5)
          .map((item) => {
            const active = isActive(item, currentPath);
            return (
              <li key={item.key} className="min-w-0 flex-1">
                <Link
                  href={item.href}
                  className={`flex h-full min-h-touch min-w-touch flex-col items-center justify-center gap-0.5 px-1 py-1 text-xs ${active ? "text-kit-accent" : "text-kit-muted"}`}
                  {...current(active)}
                >
                  {glyph(item, "h-6 w-6")}
                  <span className="max-w-full truncate">{item.label}</span>
                </Link>
              </li>
            );
          })}
      </ul>
    </nav>
  );
}

function useShortcuts(
  enabled: boolean,
  targets: readonly MenuItem[],
  navigate: (href: string) => void,
): void {
  useEffect(() => {
    if (!enabled) return undefined;
    const onKey = (event: KeyboardEvent) => {
      if (!event.altKey || event.ctrlKey || event.metaKey) return;
      const n = Number.parseInt(event.key, 10);
      const target = Number.isInteger(n) && n >= 1 ? targets[n - 1] : undefined;
      if (!target) return;
      event.preventDefault();
      navigate(target.href);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [enabled, targets, navigate]);
}

function defaultNavigate(href: string): void {
  window.location.assign(sameOriginPath(href));
}

/** 관리 화면 뼈대. 메뉴는 데이터이고, 서버가 준 스코프로 거른다. */
export function AppShell({
  theme,
  variant,
  brand,
  menu,
  scopes,
  currentPath,
  title,
  actions,
  link,
  onNavigate,
  strings,
  children,
}: AppShellProps) {
  const shell = variant ?? THEMES[theme].shell;
  const text = { ...DEFAULT_SHELL_STRINGS, ...strings };
  const Link = link ?? Anchor;
  const items = visibleMenu(menu, scopes);
  const targets = leaves(items).slice(0, 9);
  const shortcuts = new Map(targets.map((item, i) => [item.key, i + 1]));
  useShortcuts(shell === "tree-tabs", targets, onNavigate ?? defaultNavigate);

  const nav: NavProps = { items, currentPath, Link, label: text.nav };
  const header = (navInside?: ReactNode) => (
    <header className="flex min-h-kit-row items-center gap-4 border-b border-kit-line bg-kit-surface px-4">
      <div className="shrink-0 font-semibold">{brand}</div>
      {navInside}
      {title !== undefined && !navInside && (
        <h1 className="min-w-0 flex-1 truncate font-semibold">{title}</h1>
      )}
      {actions !== undefined && <div className="ml-auto flex items-center gap-2">{actions}</div>}
    </header>
  );
  // `p-4` 와 `pb-…` 을 섞지 않는다 — 앱의 Tailwind 가 `.p-4` 를 키트 CSS 뒤에 다시 내면 `p-4` 가 이긴다.
  const main = (pad = "p-4") => (
    <main className={`min-w-0 flex-1 ${pad}`}>
      {title !== undefined && shell === "topnav" && (
        <h1 className="mb-4 text-lg font-semibold">{title}</h1>
      )}
      {children}
    </main>
  );

  return (
    <ShellContext.Provider value={shell}>
      <div
        data-kit-theme={theme}
        data-kit-shell={shell}
        // 한국어는 낱말 단위로 꺾는다(낱자 꺾임 방지). 긴 낱말만 칸 안에서 끊는다.
        className="kit-root flex min-h-screen flex-col break-keep break-words font-kit"
      >
        {shell === "topnav" ? (
          <>
            {header(<TopNav {...nav} />)}
            {main()}
          </>
        ) : shell === "bottom-tabs" ? (
          <>
            {header()}
            {main(`px-4 pt-4 ${TABBAR_PAD}`)}
            <BottomTabs {...nav} />
          </>
        ) : (
          <>
            {header()}
            <div className="flex min-h-0 flex-1">
              {shell === "sidebar" && <SidebarNav {...nav} />}
              {shell === "iconbar" && <IconBar {...nav} />}
              {shell === "tree-tabs" && <TreeNav {...nav} shortcuts={shortcuts} />}
              <div className="flex min-w-0 flex-1 flex-col">
                {shell === "tree-tabs" && <TabStrip {...nav} label={text.tabs} />}
                {main()}
              </div>
            </div>
          </>
        )}
      </div>
    </ShellContext.Provider>
  );
}
