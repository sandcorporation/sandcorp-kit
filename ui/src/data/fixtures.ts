/** Storybook·시험용 가상 자료(core.yaml·audit.yaml 예시 모양). */
import type { ListPage, TimelineItem } from "../client/client.js";
import type { FieldDef } from "../form/Form.js";
import type { Column } from "./DataTable.js";

export const BOOKING_STATUS = {
  requested: { label: "신청", tone: "warn" },
  confirmed: { label: "확정", tone: "ok" },
  cancelled: { label: "취소", tone: "bad" },
  expired: { label: "만료", tone: "none" },
} as const;

export const BOOKING_COLUMNS: readonly Column[] = [
  { key: "student__name", label: "학생", sortable: true },
  { key: "student__phone", label: "연락처" },
  { key: "course__name", label: "수업", sortable: true },
  { key: "status", label: "상태", sortable: true, badge: BOOKING_STATUS },
  { key: "memo", label: "메모" },
];

export const SAMPLE_PAGE: ListPage = {
  items: [
    {
      id: 1,
      status: "requested",
      memo: "",
      course: 3,
      course__name: "수학 1반",
      student: 7,
      student__name: "가상 학생 김",
      student__phone: "010-0000-0001",
    },
    {
      id: 2,
      status: "confirmed",
      memo: "창가 자리",
      course: 3,
      course__name: "수학 1반",
      student: 8,
      student__name: "가상 학생 이",
      student__phone: "010-0000-0002",
    },
  ],
  total: 2,
  page: 1,
  page_size: 50,
};

export const BOOKING_FIELDS: readonly FieldDef[] = [
  { name: "student__phone", label: "연락처", kind: "phone" },
  {
    name: "status",
    label: "상태",
    kind: "select",
    required: true,
    options: [
      { value: "requested", label: "신청" },
      { value: "confirmed", label: "확정" },
      { value: "cancelled", label: "취소" },
    ],
  },
  { name: "memo", label: "메모", kind: "textarea" },
];

export const SAMPLE_TIMELINE: readonly TimelineItem[] = [
  {
    at: "2026-12-01T00:00:00.000000Z",
    actor: { sub: "7", kind: "user", display: "teacher" },
    via: "web",
    action: "booking.created",
    changes: { status: [null, "requested"] },
    ai_draft: null,
  },
  {
    at: "2026-12-01T00:05:00.000000Z",
    actor: { sub: "0", kind: "system", display: "AI" },
    via: "ai",
    action: "booking.updated",
    changes: { memo: ["", "창가 자리"] },
    ai_draft: { proposal: 1 },
  },
];
