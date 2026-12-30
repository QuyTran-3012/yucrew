import { describe, expect, it } from "vitest";
import { partsOf, titleOf } from "./content";

describe("library content", () => {
  for (const kind of ["rule", "review", "syntax", "structure"] as const) {
    it(`splits ${kind} headings and fences`, () => {
      const item = { id: "fallback", kind, content: "intro\n### Title\nbody\n```ts\nlet x = 1;\n```" };
      expect(titleOf(item)).toBe("Title");
      expect(partsOf(item)).toEqual([
        { type: "text", text: "intro\nbody" },
        { type: "code", text: "let x = 1;" },
      ]);
    });
  }
  it("reads a case envelope", () => {
    const item = {
      id: "case",
      kind: "case" as const,
      content: JSON.stringify({
        case: {
          title: "Pagination",
          symptom: "wrong",
          cause: "order",
          fix: "assign",
          prevention: "test",
          before: { "x.ts": "bad" },
          after: { "x.ts": "good" },
        },
      }),
    };
    expect(titleOf(item)).toBe("Pagination");
    expect(partsOf(item)).toEqual([
      {
        type: "case",
        symptom: "wrong",
        cause: "order",
        fix: "assign",
        prevention: "test",
        before: { "x.ts": "bad" },
        after: { "x.ts": "good" },
      },
    ]);
  });
  it("reads check fields", () => {
    const item = {
      id: "check",
      kind: "check" as const,
      content: JSON.stringify({ tool: "eslint", mode: "advisory", rule_ids: ["read-before-write"] }),
    };
    expect(partsOf(item)).toEqual([
      { type: "check", tool: "eslint", mode: "advisory", rules: ["read-before-write"] },
    ]);
  });
  it("reads file template fields and code", () => {
    const item = {
      id: "template",
      kind: "file_template" as const,
      content: JSON.stringify({
        kind: "parser",
        path_pattern: "src/{{name}}.ts",
        placeholders: ["name"],
        content: "export {};",
      }),
    };
    expect(partsOf(item)).toEqual([
      {
        type: "template",
        kind: "parser",
        path: "src/{{name}}.ts",
        placeholders: ["name"],
        code: "export {};",
        version: null,
        state: null,
        test: null,
        rules: [],
        versions: {},
        rights: null,
      },
    ]);
  });
  it("reads a test template as code", () => {
    expect(partsOf({ id: "test", kind: "test_template", content: "test();" })).toEqual([
      { type: "code", text: "test();" },
    ]);
  });
  it("keeps malformed input as text and uses id as title", () => {
    const item = { id: "unknown", kind: "case" as const, content: "{bad" };
    expect(titleOf(item)).toBe("unknown");
    expect(partsOf(item)).toEqual([{ type: "text", text: "{bad" }]);
  });
});

it("does not mistake a fenced heading for the title", () => {
  const item = { id: "fallback", kind: "syntax" as const, content: "```md\n# sample\n```\n## Actual\nText" };
  expect(titleOf(item)).toBe("Actual");
  expect(partsOf(item)[0]).toEqual({ type: "code", text: "# sample" });
});

it("preserves the file template metadata", () => {
  const item = {
    id: "template",
    kind: "file_template" as const,
    content: JSON.stringify({
      kind: "parser",
      path_pattern: "src/a.ts",
      placeholders: ["name"],
      content: "code",
      content_version: "1",
      state: "verified",
      test: "test.mjs",
      rule_ids: ["rule-a"],
      versions: { node: "22" },
      rights: "internal",
    }),
  };
  const part = partsOf(item)[0];
  expect(part).toMatchObject({
    type: "template",
    version: "1",
    state: "verified",
    test: "test.mjs",
    rules: ["rule-a"],
    versions: { node: "22" },
    rights: "internal",
  });
});

it("splits the paired rule examples and leaves unpaired lines as text", () => {
  const item = {
    id: "example",
    kind: "rule" as const,
    content: "### Quy tắc\nCâu chính.\nSai: Cách sai.\nĐúng: Cách đúng.\nKiểm: Thử lại.",
  };
  expect(partsOf(item)).toEqual([
    { type: "text", text: "Câu chính." },
    { type: "examples", wrong: "Cách sai.", right: "Cách đúng." },
    { type: "text", text: "Kiểm: Thử lại." },
  ]);
  expect(partsOf({ ...item, content: "### Quy tắc\nSai: Chưa có cặp." })).toEqual([
    { type: "text", text: "Sai: Chưa có cặp." },
  ]);
  expect(partsOf({ ...item, content: "### Quy tắc\n```\nSai: a\nĐúng: b\n```" })).toEqual([
    { type: "code", text: "Sai: a\nĐúng: b" },
  ]);
});
