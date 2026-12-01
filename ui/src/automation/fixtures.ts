/** 스토리·시험용 고정 자료(가상 이름, 2026-11). 모양은 spec/openapi/ai.yaml·sheets.yaml. */
import type { Stat, Task, TrendPoint } from "../dashboard/Dashboard.js";
import type { ImportJob } from "../sheets/ImportWizard.js";
import type { AiConnection, AiProposal, AiRule } from "./Automation.js";

export const SAMPLE_STATS: readonly Stat[] = [
  { key: "month", label: "11월 예약", value: 1284, unit: "건" },
  { key: "requested", label: "확정 대기", value: 7, unit: "건" },
  { key: "cancelled", label: "11월 취소", value: 12, unit: "건" },
  { key: "students", label: "수강생", value: 316, unit: "명" },
];

export const SAMPLE_TREND: readonly TrendPoint[] = Array.from({ length: 28 }, (_, i) => ({
  date: `2026-11-${String(i + 1).padStart(2, "0")}`,
  value: 30 + ((i * 7) % 23),
}));

export const SAMPLE_TASKS: readonly Task[] = [
  { key: "bookings.requested", label: "확정 대기 예약 7건", tone: "warn", href: "/bookings" },
  { key: "ai.pending", label: "AI 초안 승인 대기 3건", tone: "warn", href: "/automation" },
  { key: "ai.failed", label: "자동화 실패 1건", tone: "bad", href: "/automation" },
];

export const SAMPLE_RULES: readonly AiRule[] = [
  {
    id: 1,
    name: "신규 예약 분류",
    trigger: "booking.created",
    trigger_label: "새 예약이 들어오면",
    purpose: "classify.booking",
    purpose_label: "예약 분류",
    action: "booking.classify",
    action_label: "예약에 분류 붙이기",
    mode: "auto",
    scopes: ["booking.classify"],
    enabled: true,
    owner: "2",
    version: 1,
    runs_7d: 42,
    auto_7d: 42,
    pending: 0,
    failed_7d: 0,
  },
  {
    id: 2,
    name: "미납 독촉 초안",
    trigger: "booking.unpaid",
    trigger_label: "미납 하루가 지나면",
    purpose: "remind.unpaid",
    purpose_label: "미납 안내 문안",
    action: "booking.remind_unpaid",
    action_label: "보호자에게 미납 안내 발송",
    mode: "approve",
    scopes: ["booking.remind"],
    enabled: false,
    owner: "2",
    version: 3,
    runs_7d: 9,
    auto_7d: 0,
    pending: 3,
    failed_7d: 1,
  },
];

export const SAMPLE_CONNECTIONS: readonly AiConnection[] = [
  {
    kind: "mcp",
    name: "Claude",
    status: "connected",
    scopes: ["booking.read"],
    label: "Claude",
    kind_label: "외부 AI 도구",
    status_label: "연결됨",
    abilities: ["예약 보기"],
  },
  {
    kind: "notify",
    name: "alimtalk",
    status: "configured",
    scopes: [],
    label: "카카오 알림톡",
    kind_label: "알림",
    status_label: "연결됨",
    abilities: ["카카오 알림톡으로 알림 보내기"],
  },
  {
    kind: "ai",
    name: "fake",
    status: "fake",
    scopes: [],
    label: "시험용 AI",
    kind_label: "AI",
    status_label: "시험 연결",
    abilities: ["일일 요약 작성"],
  },
];

export const SAMPLE_PROPOSALS: readonly AiProposal[] = [
  {
    id: "01J0000000000000000000000A",
    action: "booking.remind_unpaid",
    action_label: "보호자에게 미납 안내 발송",
    status: "pending",
    version: 1,
    origin: "rule",
    reason: "미납 독촉 초안 · 가상 학생 김",
    draft_text: "가상 학생 김님, 11월 수학 1반 수강료 안내드립니다.",
    ai_draft: true,
    decision_kind: null,
    failure: null,
    created_at: "2026-11-28T07:02:00+00:00",
  },
  {
    id: "01J0000000000000000000000B",
    action: "booking.classify",
    action_label: "예약에 분류 붙이기",
    status: "executed",
    version: 2,
    origin: "rule",
    reason: "신규 예약 분류 · 가상 학생 박",
    ai_draft: true,
    decision_kind: "auto",
    failure: null,
    created_at: "2026-11-28T06:41:00+00:00",
  },
  {
    id: "01J0000000000000000000000C",
    action: "booking.contact_absent",
    action_label: "결석 학생에게 연락",
    status: "failed",
    version: 2,
    origin: "rule",
    reason: "결석 연락 초안 · 가상 학생 최",
    ai_draft: true,
    decision_kind: "human",
    failure: "수강생 메일 주소가 없다",
    created_at: "2026-11-28T00:30:00+00:00",
  },
];

export const SAMPLE_IMPORT: ImportJob = {
  id: "01J0000000000000000000000D",
  spec: "students",
  file_name: "students.xlsx",
  status: "validated",
  total: 3,
  valid: 2,
  invalid: 1,
  errors: [
    { row: 3, column: "연락처", code: "invalid", message: "형식이 틀렸다", value: "010-12" },
  ],
  commit_mode: null,
};
