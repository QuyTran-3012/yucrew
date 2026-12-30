"use client";
import { useT } from "@/lib/i18n/provider";
type Line = {
  text: string;
  old: number | null;
  next: number | null;
  kind: "added" | "removed" | "context" | "header";
};
function parseDiff(text: string) {
  const files: { name: string; lines: Line[] }[] = [];
  let old = 0;
  let next = 0;
  let inHunk = false;
  for (const textLine of text.split("\n")) {
    if (textLine.startsWith("diff --git ")) {
      files.push({ name: textLine.split(" b/").slice(1).join(" b/"), lines: [] });
      inHunk = false;
    }
    if (!files.length) files.push({ name: "", lines: [] });
    const file = files[files.length - 1];
    const hunk = /^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@/.exec(textLine);
    if (hunk) {
      old = Number(hunk[1]);
      next = Number(hunk[2]);
      inHunk = true;
      file.lines.push({ text: textLine, old: null, next: null, kind: "header" });
      continue;
    }
    if (inHunk && textLine.startsWith("+"))
      file.lines.push({ text: textLine, old: null, next: next++, kind: "added" });
    else if (inHunk && textLine.startsWith("-"))
      file.lines.push({ text: `−${textLine.slice(1)}`, old: old++, next: null, kind: "removed" });
    else if (inHunk && textLine.startsWith(" "))
      file.lines.push({ text: textLine, old: old++, next: next++, kind: "context" });
    else file.lines.push({ text: textLine, old: null, next: null, kind: "header" });
  }
  return files;
}
/** `name` đặt tên cho diff một phần không có dòng `diff --git`. */
export function DiffViewer({ text, name }: { text: string; name?: string }) {
  const t = useT();
  return (
    <div className="space-y-5">
      {parseDiff(text).map((parsed, index) => {
        const file = { ...parsed, name: parsed.name || (name ?? "") };
        return (
          <section key={index} className="min-w-0 space-y-2">
            <h3 className="font-medium [overflow-wrap:anywhere]">{file.name || t("approvals.diff")}</h3>
            <div
              role="region"
              tabIndex={0}
              aria-label={`${t("approvals.diff")} · ${file.name}`}
              className="max-h-96 overflow-auto rounded bg-sunken p-3 font-mono text-sm"
            >
              <table className="w-full text-left [&_th]:whitespace-nowrap [&_td]:whitespace-nowrap">
                <thead>
                  <tr className="h-11">
                    <th
                      scope="col"
                      className="sticky left-0 z-10 w-16 min-w-16 bg-sunken px-3 text-right font-normal text-muted-foreground"
                    >
                      {t("approvals.oldLine")}
                    </th>
                    <th
                      scope="col"
                      className="sticky left-16 z-10 w-16 min-w-16 bg-sunken px-3 text-right font-normal text-muted-foreground"
                    >
                      {t("approvals.newLine")}
                    </th>
                    <th scope="col" className="font-normal text-muted-foreground">
                      {t("approvals.diff")}
                    </th>
                  </tr>
                </thead>
                <tbody>
                  {file.lines.map((line, i) => (
                    <tr key={i}>
                      <td className="sticky left-0 w-16 min-w-16 bg-sunken px-3 text-right text-muted-foreground">
                        {line.old}
                      </td>
                      <td className="sticky left-16 w-16 min-w-16 bg-sunken px-3 text-right text-muted-foreground">
                        {line.next}
                      </td>
                      <td>
                        <span className="sr-only">
                          {line.kind === "added"
                            ? t("approvals.addedLine")
                            : line.kind === "removed"
                              ? t("approvals.removedLine")
                              : line.kind === "context"
                                ? t("approvals.contextLine")
                                : ""}
                        </span>
                        <code
                          className={`whitespace-pre ${line.kind === "added" ? "text-success" : line.kind === "removed" ? "text-danger" : ""}`}
                        >
                          {line.text}
                        </code>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </section>
        );
      })}
    </div>
  );
}
