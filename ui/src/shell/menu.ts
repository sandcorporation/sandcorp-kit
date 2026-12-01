import { hasScope } from "../scope/scope.js";
import type { IconName } from "./icons.js";

export interface MenuItem {
  readonly key: string;
  readonly label: string;
  readonly href: string;
  /** 이 스코프가 서버가 준 실효 스코프에 없으면 숨긴다. */
  readonly scope?: string;
  /** 아이콘 막대(t3)·아래 탭(t5)에 쓰는 짧은 표시. 없으면 이름 첫 글자. */
  /** 선 아이콘 이름(`ICON_NAMES`). 없으면 기본 아이콘 — 글자 한 자를 쓰지 않는다. */
  readonly icon?: IconName;
  readonly children?: readonly MenuItem[];
}

/** 서버가 준 스코프로 메뉴를 거른다. 부모가 숨으면 자식도 숨는다. */
export function visibleMenu(menu: readonly MenuItem[], scopes: readonly string[]): MenuItem[] {
  const out: MenuItem[] = [];
  for (const item of menu) {
    if (item.scope !== undefined && !hasScope(scopes, item.scope)) continue;
    const children = item.children ? visibleMenu(item.children, scopes) : undefined;
    out.push(children ? { ...item, children } : item);
  }
  return out;
}

/** 단축키·탭에 쓰는 잎 목록(깊이 우선). */
export function leaves(menu: readonly MenuItem[]): MenuItem[] {
  return menu.flatMap((item) => (item.children?.length ? leaves(item.children) : [item]));
}

export function isActive(item: MenuItem, currentPath: string): boolean {
  if (currentPath === item.href) return true;
  const base = item.href.endsWith("/") ? item.href : `${item.href}/`;
  return item.href !== "/" && currentPath.startsWith(base);
}
