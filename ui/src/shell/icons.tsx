/** 메뉴 아이콘 — 단색 선(24 격자, `currentColor`). 이름이 없거나 모르는 이름이면 기본 아이콘. */

export const ICON_NAMES = [
  "home",
  "calendar",
  "users",
  "bolt",
  "shield",
  "file",
  "settings",
  "list",
] as const;

export type IconName = (typeof ICON_NAMES)[number];

const PATHS: Readonly<Record<IconName, string>> = {
  home: "M3 11 12 4l9 7M5 10v10h5v-6h4v6h5V10",
  calendar: "M4 6h16v14H4zM4 10h16M8 3v4M16 3v4",
  users:
    "M9 11a3.5 3.5 0 1 0 0-7 3.5 3.5 0 0 0 0 7zM2.5 20a6.5 6.5 0 0 1 13 0M16 4.5a3.5 3.5 0 0 1 0 6.5M18 14a6.5 6.5 0 0 1 3.5 6",
  bolt: "M13 3 5 14h6l-1 7 8-11h-6z",
  shield: "M12 3l8 3v6c0 4.5-3.4 8-8 9-4.6-1-8-4.5-8-9V6z",
  file: "M6 3h8l4 4v14H6zM14 3v4h4M9 12h6M9 16h6",
  settings:
    "M12 15a3 3 0 1 0 0-6 3 3 0 0 0 0 6zM19 12l2-1-1-3-2 .2-1.2-1.2L17 5l-3-1-1 2h-2L10 4 7 5l.2 2L6 8.2 4 8l-1 3 2 1v0l-2 1 1 3 2-.2 1.2 1.2L7 19l3 1 1-2h2l1 2 3-1-.2-2 1.2-1.2 2 .2 1-3z",
  list: "M8 6h13M8 12h13M8 18h13M3.5 6h.01M3.5 12h.01M3.5 18h.01",
};

export function isIconName(value: unknown): value is IconName {
  return typeof value === "string" && (ICON_NAMES as readonly string[]).includes(value);
}

export function MenuIcon({
  name,
  className = "h-5 w-5",
}: {
  name?: string | undefined;
  className?: string | undefined;
}) {
  const d = PATHS[isIconName(name) ? name : "list"];
  return (
    <svg
      aria-hidden="true"
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth={1.75}
      strokeLinecap="round"
      strokeLinejoin="round"
      className={className}
      data-icon={isIconName(name) ? name : "list"}
    >
      <path d={d} />
    </svg>
  );
}
