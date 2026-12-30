import type { components } from "@/generated/api";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Select, SelectField } from "@/components/ui/select";
import type { Scope, BindingIssue } from "./binding-checks";
import { bindingMessages, detectionReasons } from "./binding-messages";
import { stackName } from "./names";

type View = components["schemas"]["BindingView"];
type Props = {
  view: View;
  rows: Scope[];
  owner: boolean;
  locale: "en" | "vi";
  issues: (BindingIssue | null)[];
  refused: { folder: string; text: string } | null;
  update: (index: number, row: Scope) => void;
  remove: (index: number) => void;
  add: (row: Scope) => void;
};
export const keyOf = (row: { path: string; stack_id: string | null }) => `${row.path}\0${row.stack_id}`;
export function BindingRows({ view, rows, owner, locale, issues, refused, update, remove, add }: Props) {
  const m = bindingMessages[locale];
  const entries = view.proposal?.entries ?? [];
  const empty = rows.some((row) =>
    Object.keys(view.stacks.find((s) => s.id === row.stack_id)?.supports ?? {}).some(
      (name) => !row.versions[name],
    ),
  );
  return (
    <>
      {empty && <p className="text-xs text-muted-foreground">{m.unknown}</p>}
      {rows.map((row, index) => {
        const stack = view.stacks.find((item) => item.id === row.stack_id);
        const scan = entries.find((item) => keyOf(item) === keyOf(row));
        const names = Array.from(
          new Set([
            ...Object.keys(scan?.versions ?? {}),
            ...Object.keys(row.versions).filter((name) => row.versions[name]),
          ]),
        );
        const changes = names.filter((name) => (row.versions[name] || undefined) !== scan?.versions[name]);
        const issue = issues[index];
        return (
          <div
            key={index}
            className="flex min-w-0 flex-col gap-3 border-t border-border pt-4 lg:flex-row lg:items-start"
          >
            <label className="grid min-w-0 content-start gap-2 lg:w-48">
              {m.folder}
              <Input
                className="w-full min-w-0"
                aria-label={m.folder}
                value={row.path}
                disabled={!owner}
                onChange={(e) => update(index, { ...row, path: e.target.value })}
              />
              {row.path === "." && <small>{m.root}</small>}
            </label>
            <SelectField label={m.stack} layout="stacked" htmlFor={`stack-${index}`} className="lg:w-40">
              <Select
                id={`stack-${index}`}
                value={row.stack_id}
                disabled={!owner}
                onChange={(e) => update(index, { ...row, stack_id: e.target.value, versions: {} })}
              >
                <option value="">{m.choose}</option>
                {view.stacks.map((item) => (
                  <option key={item.id} value={item.id}>
                    {stackName(item.id)}
                  </option>
                ))}
              </Select>
            </SelectField>
            {Object.keys(stack?.supports ?? {}).map((name) => (
              <label key={name} className="grid min-w-0 content-start gap-2 lg:w-32">
                {stackName(name)}
                <Input
                  className="w-full min-w-0"
                  aria-label={stackName(name)}
                  value={row.versions[name] ?? ""}
                  disabled={!owner}
                  onChange={(e) =>
                    update(index, { ...row, versions: { ...row.versions, [name]: e.target.value } })
                  }
                />
                {!row.versions[name] && typeof scan?.unknown[name] === "string" && (
                  <small className="text-muted-foreground">
                    {detectionReasons[locale][scan.unknown[name] as string] ?? m.noData}
                  </small>
                )}
              </label>
            ))}
            <div className="min-w-0 flex-1 space-y-2 text-sm lg:pt-8">
              {issue ? (
                <p role="alert">
                  {m[`${issue}Error`]}
                  {issue === "unsupported" &&
                    ` ${m.supported}: ${Object.entries(stack?.supports ?? {})
                      .map(([name, version]) => `${stackName(name)} ${version}`)
                      .join(", ")}.`}
                </p>
              ) : refused?.folder === row.path ? (
                <p role="alert">{refused.text}</p>
              ) : !scan ? (
                m.scanMissing
              ) : changes.length ? (
                <>
                  <p>
                    {m.scanVersion}{" "}
                    {changes
                      .map(
                        (name) =>
                          `${stackName(name)} ${typeof scan.versions[name] === "string" ? scan.versions[name] : m.noData}`,
                      )
                      .join(", ")}
                  </p>
                  {owner && (
                    <Button
                      size="sm"
                      variant="outline"
                      onClick={() =>
                        update(index, {
                          ...row,
                          versions: Object.fromEntries(
                            Object.entries(scan.versions).filter(
                              (entry): entry is [string, string] => typeof entry[1] === "string",
                            ),
                          ),
                        })
                      }
                    >
                      {m.takeThis}
                    </Button>
                  )}
                </>
              ) : (
                m.scanSame
              )}
            </div>
            {owner && (
              <Button
                size="sm"
                variant="outline"
                className="self-start lg:mt-7"
                onClick={() => remove(index)}
              >
                {m.remove}
              </Button>
            )}
          </div>
        );
      })}
      {entries
        .filter((entry) => entry.stack_id && !rows.some((row) => keyOf(row) === keyOf(entry)))
        .map((entry) => (
          <div
            key={keyOf(entry)}
            className="flex flex-wrap items-center gap-3 border-t border-border pt-3 text-sm text-muted-foreground"
          >
            <span>
              {entry.path === "." ? m.root : entry.path} · {stackName(entry.stack_id!)} · {m.scanFound}
            </span>
            {owner && (
              <Button
                size="sm"
                variant="outline"
                onClick={() =>
                  add({
                    path: entry.path,
                    stack_id: entry.stack_id!,
                    versions: Object.fromEntries(
                      Object.entries(entry.versions).filter(
                        (v): v is [string, string] => typeof v[1] === "string",
                      ),
                    ),
                  })
                }
              >
                {m.addFound}
              </Button>
            )}
          </div>
        ))}
    </>
  );
}
