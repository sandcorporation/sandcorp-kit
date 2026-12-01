import type { Meta, StoryObj } from "@storybook/react-vite";
import { AppShell } from "./AppShell.js";
import { SAMPLE_MENU, SAMPLE_SCOPES } from "./fixtures.js";

const meta = {
  title: "뼈대/AppShell",
  component: AppShell,
  args: {
    theme: "t1-classic",
    brand: "한빛수학학원",
    title: "대시보드",
    menu: SAMPLE_MENU,
    scopes: SAMPLE_SCOPES,
    currentPath: "/bookings",
    children: <div className="rounded-kit bg-kit-surface p-4 shadow-kit">내용</div>,
  },
} satisfies Meta<typeof AppShell>;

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
