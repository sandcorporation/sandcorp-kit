import type { MenuItem } from "@sandcorp-kit/ui";

export const MENU: readonly MenuItem[] = [
  { key: "dashboard", label: "대시보드", href: "/", icon: "home" },
  { key: "bookings", label: "예약", href: "/bookings", scope: "booking.read", icon: "calendar" },
  { key: "students", label: "수강생", href: "/students", scope: "student.read", icon: "users" },
  { key: "automation", label: "자동화", href: "/automation", scope: "ai.read", icon: "bolt" },
];
