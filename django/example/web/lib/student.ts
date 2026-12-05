import type { Column } from "@sandcorp-kit/ui";

export const STUDENT_COLUMNS: readonly Column[] = [
  { key: "name", label: "이름", sortable: true },
  { key: "phone", label: "연락처", sortable: true },
  { key: "email", label: "이메일" },
  { key: "course__name", label: "수업" },
  { key: "guardian_phone", label: "보호자 연락처" },
];

export const STUDENT_FIELDS: readonly { key: string; label: string }[] = [
  { key: "name", label: "이름" },
  { key: "phone", label: "연락처" },
  { key: "email", label: "이메일" },
  { key: "guardian_phone", label: "보호자 연락처" },
];
