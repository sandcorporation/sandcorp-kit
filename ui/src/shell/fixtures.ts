import type { MenuItem } from "./menu.js";

/** 이야기·시험용 메뉴(데모 학원 관리 화면과 같은 모양). */
export const SAMPLE_MENU: readonly MenuItem[] = [
  { key: "dashboard", label: "대시보드", href: "/", icon: "home" },
  {
    key: "bookings",
    label: "예약",
    href: "/bookings",
    scope: "booking.read",
    icon: "calendar",
    children: [
      { key: "bookings-list", label: "예약 목록", href: "/bookings", scope: "booking.read" },
      { key: "students", label: "수강생", href: "/students", scope: "booking.read" },
    ],
  },
  { key: "automation", label: "자동화", href: "/automation", scope: "ai.read", icon: "bolt" },
  { key: "roles", label: "역할", href: "/roles", scope: "role.read", icon: "shield" },
];

export const SAMPLE_SCOPES: readonly string[] = ["booking.*", "ai.read"];
