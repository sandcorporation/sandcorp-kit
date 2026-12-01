import type { Column, FieldDef } from "@sandcorp-kit/ui";

export const STATUS = {
  requested: { label: "신청", tone: "warn" },
  confirmed: { label: "확정", tone: "ok" },
  cancelled: { label: "취소", tone: "bad" },
  expired: { label: "만료", tone: "none" },
} as const;

const KST = new Intl.DateTimeFormat("ko-KR", {
  timeZone: "Asia/Seoul",
  month: "2-digit",
  day: "2-digit",
  hour: "2-digit",
  minute: "2-digit",
  hourCycle: "h23",
});

export const COLUMNS: readonly Column[] = [
  { key: "student__name", label: "학생", sortable: true },
  { key: "student__phone", label: "연락처", sortable: true },
  { key: "course__name", label: "수업", sortable: true },
  {
    key: "starts_at",
    label: "시작",
    sortable: true,
    format: (v) => (typeof v === "string" ? KST.format(new Date(v)) : ""),
  },
  { key: "status", label: "상태", sortable: true, badge: STATUS },
  { key: "memo", label: "메모" },
];

export const FIELDS: readonly FieldDef[] = [
  {
    name: "status",
    label: "상태",
    kind: "select",
    required: true,
    options: [
      { value: "requested", label: "신청" },
      { value: "confirmed", label: "확정" },
      { value: "cancelled", label: "취소" },
      { value: "expired", label: "만료" },
    ],
  },
  { name: "memo", label: "메모", kind: "textarea" },
];

export const TIMELINE_STRINGS = {
  actions: { "booking.created": "예약 등록", "booking.updated": "예약 고침" },
  fields: { status: "상태", memo: "메모", course: "수업", student: "학생", starts_at: "시작" },
};
