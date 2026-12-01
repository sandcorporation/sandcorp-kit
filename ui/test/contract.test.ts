// @vitest-environment node
import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";
import { parse } from "yaml";

describe("규약 대조(spec/openapi)", () => {
  const load = (name: string) =>
    parse(readFileSync(new URL(`../../spec/openapi/${name}`, import.meta.url), "utf8")) as {
      components: { schemas: Record<string, { required: string[] }> };
    };
  // 타입의 필수 키가 규약의 required 와 같은지 — 규약이 바뀌면 여기서 깨진다.
  it.each([
    ["core.yaml", "Error", ["error", "message", "fields"]],
    ["core.yaml", "ListPage", ["items", "total", "page", "page_size"]],
    [
      "audit.yaml",
      "TimelineItem",
      ["at", "actor", "via", "action", "action_label", "changes", "labels", "shown", "ai_draft"],
    ],
  ])("%s %s", (file, schema, keys) => {
    expect(load(file).components.schemas[schema]?.required).toEqual(keys);
  });
});
