import type { Meta, StoryObj } from "@storybook/react-vite";
import { createKitClient } from "../client/client.js";
import { AiSummaryCard, StatTile, TaskList, TrendChart } from "../dashboard/Dashboard.js";
import { NextActionBox } from "../detail/NextActionBox.js";
import { ImportWizard } from "../sheets/ImportWizard.js";
import type { ThemeName } from "../themes/tokens.js";
import { ConnectionList, RuleCard, RunLog } from "./Automation.js";
import {
  SAMPLE_CONNECTIONS,
  SAMPLE_PROPOSALS,
  SAMPLE_RULES,
  SAMPLE_STATS,
  SAMPLE_TASKS,
  SAMPLE_TREND,
} from "./fixtures.js";

const offline = createKitClient("", { kind: "session" }, () =>
  Promise.reject(new Error("offline")),
);

function Screens({ theme }: { theme: ThemeName }) {
  return (
    <div data-kit-theme={theme} className="kit-root flex flex-col gap-4 p-4 font-kit">
      <div className="grid grid-cols-2 gap-4 lg:grid-cols-4">
        {SAMPLE_STATS.map((stat) => (
          <StatTile key={stat.key} stat={stat} />
        ))}
      </div>
      <TrendChart title="날짜별 예약" points={SAMPLE_TREND} />
      <TaskList title="할 일" items={SAMPLE_TASKS} />
      <AiSummaryCard summary={{ text: "확정 대기 7건\n취소 2건 증가" }} onCreate={() => {}} />
      <NextActionBox
        actions={[{ key: "remind_unpaid", label: "미납 안내 메일 초안", reason: "확정 없음" }]}
        onPropose={() => {}}
      />
      {SAMPLE_RULES.map((rule) => (
        <RuleCard key={rule.id} rule={rule} onToggle={() => {}} />
      ))}
      <ConnectionList title="연결" items={SAMPLE_CONNECTIONS} />
      <RunLog
        title="실행 기록"
        items={SAMPLE_PROPOSALS}
        tab="all"
        onTab={() => {}}
        onApprove={() => {}}
        onReject={() => {}}
      />
      <ImportWizard client={offline} spec="students" title="수강생 일괄 등록" />
    </div>
  );
}

const meta = {
  title: "대시보드·자동화·가져오기/Screens",
  component: Screens,
  args: { theme: "t1-classic" },
} satisfies Meta<typeof Screens>;
export default meta;
type Story = StoryObj<typeof meta>;

export const Classic: Story = { args: { theme: "t1-classic" } };
export const Minimal: Story = { args: { theme: "t2-minimal" } };
export const Dark: Story = { args: { theme: "t3-dark" } };
export const Dense: Story = { args: { theme: "t4-dense" } };
export const Mobile: Story = {
  args: { theme: "t5-mobile" },
  globals: { viewport: { value: "mobile1" } },
};
