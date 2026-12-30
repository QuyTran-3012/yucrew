import { roleName } from "@/features/runtime/choice-messages";
import type { AssignmentRow } from "@/lib/assignments";
import { stageLabel } from "@/lib/registry";
import { en, vi } from "./messages";

export function rowName(row: AssignmentRow, locale: "en" | "vi") {
  const m = locale === "vi" ? vi : en;
  const name =
    row.scope === "work"
      ? (m.workNames[row.item] ?? row.item)
      : row.scope === "stage"
        ? stageLabel(row.item, locale)
        : roleName(row.role, locale);
  return row.level ? `${name}, ${m[row.level].toLowerCase()}` : name;
}
