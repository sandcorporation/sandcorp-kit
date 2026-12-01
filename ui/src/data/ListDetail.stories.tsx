import type { Meta, StoryObj } from "@storybook/react-vite";
import { z } from "zod";
import { Timeline } from "../detail/Timeline.js";
import { Form } from "../form/Form.js";
import type { ThemeName } from "../themes/tokens.js";
import { DataTable } from "./DataTable.js";
import { FilterBar } from "./FilterBar.js";
import { BOOKING_COLUMNS, BOOKING_FIELDS, SAMPLE_PAGE, SAMPLE_TIMELINE } from "./fixtures.js";

function ListDetail({ theme }: { theme: ThemeName }) {
  return (
    <div data-kit-theme={theme} className="kit-root flex flex-col gap-4 p-4 font-kit">
      <FilterBar
        value={{ q: "", chips: { status: ["requested"] } }}
        chips={[
          {
            key: "status",
            label: "상태",
            options: [
              { value: "requested", label: "신청" },
              { value: "confirmed", label: "확정" },
            ],
          },
        ]}
        onChange={() => {}}
      />
      <DataTable
        caption="예약"
        columns={BOOKING_COLUMNS}
        page={SAMPLE_PAGE}
        sort="status"
        onSort={() => {}}
        selected={new Set([1])}
        onSelectedChange={() => {}}
        onPage={() => {}}
      />
      <Form
        fields={BOOKING_FIELDS}
        initial={SAMPLE_PAGE.items[0] ?? { id: 0 }}
        schema={z.object({})}
        onSubmit={async () => {}}
      />
      <Timeline items={SAMPLE_TIMELINE} />
    </div>
  );
}

const meta = {
  title: "목록·상세/ListDetail",
  component: ListDetail,
  args: { theme: "t1-classic" },
} satisfies Meta<typeof ListDetail>;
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
