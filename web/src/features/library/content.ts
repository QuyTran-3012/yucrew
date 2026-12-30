import type { components } from "@/generated/api";
type Item = Pick<components["schemas"]["ItemView"], "id" | "kind" | "content">;
type CasePart = {
  type: "case";
  symptom: string | null;
  cause: string | null;
  fix: string | null;
  prevention: string | null;
  before: Record<string, string>;
  after: Record<string, string>;
};
export type Part =
  | { type: "text"; text: string }
  | { type: "code"; text: string }
  | { type: "heading"; text: string }
  | { type: "examples"; wrong: string; right: string }
  | CasePart
  | { type: "check"; tool: string | null; mode: string | null; rules: string[] }
  | {
      type: "template";
      kind: string | null;
      path: string | null;
      placeholders: string[];
      code: string | null;
      version: string | null;
      state: string | null;
      test: string | null;
      rules: string[];
      versions: Record<string, string>;
      rights: string | null;
    };
const str = (v: unknown): string | null => (typeof v === "string" ? v : null);
const record = (v: unknown): Record<string, unknown> | null =>
  v !== null && typeof v === "object" && !Array.isArray(v) ? (v as Record<string, unknown>) : null;
const strings = (v: unknown): string[] =>
  Array.isArray(v) ? v.filter((x): x is string => typeof x === "string") : [];
const files = (v: unknown): Record<string, string> =>
  Object.fromEntries(
    Object.entries(record(v) ?? {}).filter(
      (entry): entry is [string, string] => typeof entry[1] === "string",
    ),
  );
function json(item: Item): Record<string, unknown> | null {
  try {
    return record(JSON.parse(item.content ?? ""));
  } catch {
    return null;
  }
}
const prose = (item: Item) => ["rule", "review", "syntax", "structure"].includes(item.kind);
function titleIndex(lines: string[]): number {
  let code = false;
  for (let i = 0; i < lines.length; i++) {
    if (/^\s*```/.test(lines[i])) code = !code;
    else if (!code && /^#{1,6}\s+/.test(lines[i])) return i;
  }
  return -1;
}
export function parseItem(item: Item): { title: string; parts: Part[] } {
  const content = item.content;
  if (prose(item)) {
    const lines = (content ?? "").split("\n");
    const index = titleIndex(lines);
    const title =
      index < 0
        ? item.id
        : lines[index]
            .replace(/^#{1,6}\s+/, "")
            .replace(/\s*#+\s*$/, "")
            .trim() || item.id;
    if (index >= 0) lines.splice(index, 1);
    const parts: Part[] = [];
    let buffer: string[] = [];
    let code = false;
    const flush = () => {
      const text = buffer.join("\n").replace(/^\n+|\n+$/g, "");
      if (text) parts.push({ type: code ? "code" : "text", text });
      buffer = [];
    };
    for (let i = 0; i < lines.length; i++) {
      const line = lines[i];
      if (/^\s*```/.test(line)) {
        flush();
        code = !code;
      } else if (!code && /^#{1,6}\s+/.test(line)) {
        flush();
        parts.push({ type: "heading", text: line.replace(/^#{1,6}\s+/, "") });
      } else if (
        item.kind === "rule" &&
        !code &&
        /^Sai:\s*\S/.test(line) &&
        /^Đúng:\s*\S/.test(lines[i + 1] ?? "")
      ) {
        flush();
        parts.push({
          type: "examples",
          wrong: line.replace(/^Sai:\s*/, ""),
          right: lines[++i].replace(/^Đúng:\s*/, ""),
        });
      } else buffer.push(line);
    }
    flush();
    return { title, parts };
  }
  if (content === null) return { title: item.id, parts: [] };
  const data = item.kind === "test_template" ? null : json(item);
  const title = item.kind === "case" ? (str(record(data?.case)?.title) ?? item.id) : item.id;
  return { title, parts: structuredParts(item, data) };
}
export const titleOf = (item: Item) => parseItem(item).title;
export const partsOf = (item: Item) => parseItem(item).parts;
function structuredParts(item: Item, data: Record<string, unknown> | null): Part[] {
  const content = item.content;
  if (content === null) return [];
  if (item.kind === "test_template") return [{ type: "code", text: content }];
  if (item.kind === "case") {
    const c = record(data?.case);
    if (c)
      return [
        {
          type: "case",
          symptom: str(c.symptom),
          cause: str(c.cause),
          fix: str(c.fix),
          prevention: str(c.prevention),
          before: files(c.before),
          after: files(c.after),
        },
      ];
  }
  if (item.kind === "check" && data)
    return [{ type: "check", tool: str(data.tool), mode: str(data.mode), rules: strings(data.rule_ids) }];
  if (item.kind === "file_template" && data)
    return [
      {
        type: "template",
        kind: str(data.kind),
        path: str(data.path_pattern),
        placeholders: strings(data.placeholders),
        code: str(data.content),
        version: str(data.content_version),
        state: str(data.state),
        test: str(data.test),
        rules: strings(data.rule_ids),
        versions: files(data.versions),
        rights: str(data.rights),
      },
    ];
  return [{ type: "text", text: content }];
}
