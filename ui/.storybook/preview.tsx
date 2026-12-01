import type { Preview } from "@storybook/react-vite";
import "../src/styles.css";
import { THEMES, themeCss } from "../src/themes/tokens";

const vars = Object.values(THEMES).map(themeCss).join("");

const preview: Preview = {
  parameters: { layout: "fullscreen" },
  decorators: [
    (Story) => (
      <>
        <style>{vars}</style>
        <Story />
      </>
    ),
  ],
};

export default preview;
