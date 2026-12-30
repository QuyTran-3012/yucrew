import type { components } from "@/generated/api";

type Schema = components["schemas"];
export type Scope = Schema["LibraryScope-Input"];
type Stack = Schema["StackView"];
export type BindingIssue = "folder" | "stack" | "duplicate" | "exact" | "unsupported" | "versionConflict";
const exact = /^[0-9]+(?:\.[0-9]+){0,2}(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?$/;

export function checkBindings(rows: Scope[], stacks: Stack[]): (BindingIssue | null)[] {
  return rows.map((row, index) => {
    if (
      row.path !== "." &&
      (!row.path ||
        row.path.length > 1024 ||
        row.path.startsWith("/") ||
        /[\x00-\x1f\x7f\\]/.test(row.path) ||
        row.path.split("/").some((part) => !part || part === "." || part === ".."))
    )
      return "folder";
    const stack = stacks.find((item) => item.id === row.stack_id);
    if (!stack) return "stack";
    if (rows.some((other, i) => i !== index && other.path === row.path && other.stack_id === row.stack_id))
      return "duplicate";
    for (const [name, version] of Object.entries(row.versions)) {
      if (!version) continue;
      if (version.length > 100 || !exact.test(version)) return "exact";
      const support = stack.supports[name];
      if (
        !support ||
        (/[+-]/.test(version) || /[+-]/.test(support)
          ? version !== support
          : version !== support && !version.startsWith(`${support}.`))
      )
        return "unsupported";
      if (
        rows.some(
          (other, i) =>
            i !== index &&
            other.path === row.path &&
            other.versions[name] &&
            other.versions[name] !== version,
        )
      )
        return "versionConflict";
    }
    return null;
  });
}
