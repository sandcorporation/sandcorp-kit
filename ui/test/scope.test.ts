// @vitest-environment node
import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";
import { hasScope, isScope, isScopePattern } from "../src/scope/scope.js";

interface Case {
  name: string;
  op: string;
  value?: string;
  held?: string[];
  scope?: string;
  expect: { pattern?: boolean; scope?: boolean; allowed?: boolean };
}

const vectors: { cases: Case[] } = JSON.parse(
  readFileSync(new URL("../../spec/vectors/perm/scopes.json", import.meta.url), "utf8"),
);

describe("spec/vectors/perm/scopes.json", () => {
  for (const c of vectors.cases.filter((v) => v.op === "grammar")) {
    it(c.name, () => {
      expect(isScopePattern(c.value ?? "")).toBe(c.expect.pattern);
      expect(isScope(c.value ?? "")).toBe(c.expect.scope);
    });
  }
  for (const c of vectors.cases.filter((v) => v.op === "has")) {
    it(c.name, () => {
      expect(hasScope(c.held ?? [], c.scope ?? "")).toBe(c.expect.allowed);
    });
  }
});
