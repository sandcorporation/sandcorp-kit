import { composeStories } from "@storybook/react-vite";
import { cleanup, render } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import * as screenStories from "../src/automation/Screens.stories.js";
import * as listStories from "../src/data/ListDetail.stories.js";
import * as shellStories from "../src/shell/AppShell.stories.js";

afterEach(cleanup);

// Storybook 타입 5 × 컴포넌트 스냅샷(M8 시험 기준).
const groups = {
  AppShell: composeStories(shellStories),
  ListDetail: composeStories(listStories),
  Screens: composeStories(screenStories),
};

describe("Storybook 스냅샷", () => {
  for (const [component, stories] of Object.entries(groups)) {
    for (const [name, Story] of Object.entries(stories)) {
      it(`${component}/${name}`, () => {
        const { container } = render(<Story />);
        expect(container.innerHTML).toMatchSnapshot();
      });
    }
  }
});
