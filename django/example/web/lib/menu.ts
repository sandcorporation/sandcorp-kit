import type { MenuItem } from "@sandcorp-kit/ui";

// 주 메뉴 하나 — 관리 화면과 쇼핑(키트 commerce) 화면이 같은 메뉴를 쓴다. 쇼핑은 주문 스코프가 있는 역할에게만 보인다.
export const MENU: readonly MenuItem[] = [
  { key: "dashboard", label: "대시보드", href: "/", icon: "home" },
  { key: "bookings", label: "예약", href: "/bookings", scope: "booking.read", icon: "calendar" },
  { key: "students", label: "수강생", href: "/students", scope: "student.read", icon: "users" },
  { key: "automation", label: "자동화", href: "/automation", scope: "ai.read", icon: "bolt" },
  { key: "shop", label: "상품", href: "/shop", scope: "commerce.order", icon: "list" },
  { key: "cart", label: "장바구니", href: "/cart", scope: "commerce.order", icon: "file" },
  { key: "orders", label: "내 주문", href: "/orders", scope: "commerce.order", icon: "calendar" },
];
