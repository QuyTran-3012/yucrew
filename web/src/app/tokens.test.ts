import { readFileSync, readdirSync, existsSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it } from "vitest";

const invalid =
  /#[\da-fA-F]{3,8}\b|\b(?:bg|text|border|ring|outline|fill|stroke)-(?:white|black|slate|gray|zinc|neutral|stone|red|orange|amber|yellow|lime|green|emerald|teal|cyan|sky|blue|indigo|violet|purple|fuchsia|pink|rose)(?:-\d{2,3})?\b/;
function sourceFiles(dir: string): string[] {
  if (!existsSync(dir)) return [];
  return readdirSync(dir, { withFileTypes: true }).flatMap((entry) =>
    entry.isDirectory()
      ? sourceFiles(join(dir, entry.name))
      : /\.[jt]sx?$/.test(entry.name) && !entry.name.endsWith(".test.tsx")
        ? [join(dir, entry.name)]
        : [],
  );
}
describe("design tokens", () => {
  it("contains the required semantic tokens", () => {
    const css = readFileSync("src/app/tokens.css", "utf8");
    const expected = {
      background: "navy-950",
      "primary-hover": "violet-600",
      sunken: "navy-1000",
      input: "navy-400",
      ring: "violet-300",
      success: "mint-300",
      "success-surface": "mint-950",
      warning: "gold-300",
      "warning-surface": "gold-950",
      danger: "red-300",
      "danger-surface": "red-950",
      info: "blue-300",
      "info-surface": "blue-950",
    };
    for (const [name, value] of Object.entries(expected))
      expect(css).toContain(`--${name}: var(--${value});`);
  });
  it("rejects hex and default palette classes", () => {
    expect("bg-slate-900").toMatch(invalid);
    expect("#abc123").toMatch(invalid);
    for (const file of [...sourceFiles("src/components"), ...sourceFiles("src/features")])
      expect(readFileSync(file, "utf8"), file).not.toMatch(invalid);
  });
});
