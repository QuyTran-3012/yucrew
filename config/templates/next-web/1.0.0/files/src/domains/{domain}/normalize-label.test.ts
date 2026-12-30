import { describe, expect, it } from "vitest";
import { normalizeLabel } from "./index";

describe("{{domain}} domain", () => {
  it("normalizes a label", () => {
    expect(normalizeLabel("  Hello World  ")).toBe("hello world");
  });
});
