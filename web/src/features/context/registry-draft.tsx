import { LibraryDiff } from "./library-diff";
import { libraryCheck } from "./library-messages";
import { AskButton } from "@/features/ask-manager/ask-button";
import { stageLabel } from "@/lib/registry";
import { Card } from "@/components/ui/card";
import { Badge } from "@/components/ui/badge";
import type { AgentDraft } from "@/lib/agent-management";
import { messages as fleetMessages } from "@/features/fleet/messages";
import { draftMessages } from "./draft-messages";
type Props = { draft: AgentDraft | null; locale: "en" | "vi"; stageId?: string; unsaved?: boolean };
const record = (v: unknown): Record<string, unknown> =>
  v && typeof v === "object" && !Array.isArray(v) ? (v as Record<string, unknown>) : {};
export function RegistryDraft({ draft, locale, stageId, unsaved = false }: Props) {
  const m = draftMessages[locale];
  const format = (value: unknown, field: string): string => {
    if (Array.isArray(value)) return value.length ? value.map((v) => format(v, field)).join(", ") : m.none;
    if (value == null) return m.none;
    if (field === "model_tier") {
      const levels: Record<string, string> = {
        cheap: fleetMessages[locale].lowCost,
        strong: fleetMessages[locale].strong,
        risk: fleetMessages[locale].byTaskRisk,
      };
      return levels[String(value)] ?? String(value);
    }
    return typeof value === "number" ? value.toLocaleString(locale) : String(value);
  };
  const checks = draft?.checkResult?.checks;
  return (
    <Card className="space-y-4 p-5">
      <div className="flex items-center justify-between gap-2">
        <h3 className="text-lg font-semibold">{m.title}</h3>
        {draft && <Badge className="bg-warning-surface text-warning">{m.unused}</Badge>}
      </div>
      {!draft ? (
        <p>{unsaved ? m.unsaved : m.empty}</p>
      ) : (
        <>
          {unsaved && <p>{m.unsaved}</p>}
          <div className="space-y-2">
            <h4 className="font-medium">{m.differences}</h4>
            {draft.diff === null ? (
              <p>{m.unavailable}</p>
            ) : (
              Object.entries(draft.diff).flatMap(([field, entries]) =>
                Object.entries(record(entries)).map(([key, raw]) => {
                  const diff = record(raw);
                  const label = m.fields[field as keyof typeof m.fields] ?? field;
                  if (field === "library") {
                    return (
                      <LibraryDiff key={`${field}-${key}`} old={diff.old} next={diff.new} locale={locale} />
                    );
                  }
                  return (
                    <div key={`${field}-${key}`}>
                      <strong className="text-sm font-medium text-muted-foreground">{label}</strong>
                      {field === "prompts" ? (
                        <pre
                          className="max-h-64 overflow-auto whitespace-pre-wrap rounded bg-muted p-3 text-xs"
                          tabIndex={0}
                        >
                          {String(diff.unified ?? "")}
                        </pre>
                      ) : (
                        <p>
                          {format(diff.old, field)} → {format(diff.new, field)}
                        </p>
                      )}
                    </div>
                  );
                }),
              )
            )}
          </div>
          {stageId && (
            <AskButton
              locale={locale}
              action="changes"
              stageId={stageId}
              name={stageLabel(stageId, locale)}
            />
          )}
          <div className="space-y-2">
            <h4 className="font-medium">{m.checks}</h4>
            {!Array.isArray(checks) ? (
              <p>{m.unchecked}</p>
            ) : (
              <ul className="space-y-2">
                {checks.map((raw, index) => {
                  const check = record(raw);
                  const code = String(check.code ?? "");
                  const description =
                    libraryCheck(check, locale) ?? m.checksText[code as keyof typeof m.checksText] ?? code;
                  return (
                    <li key={`${code}-${index}`}>
                      <Badge
                        className={
                          check.passed ? "bg-success-surface text-success" : "bg-danger-surface text-danger"
                        }
                      >
                        {check.passed ? m.passed : m.failed}
                      </Badge>{" "}
                      <span>
                        {check.passed
                          ? description.split(". ")[0] + (description.includes(". ") ? "." : "")
                          : description}
                      </span>
                      {!check.passed &&
                        (typeof check.value === "number" || typeof check.limit === "number") && (
                          <p>
                            {typeof check.value === "number" && `${m.value}: ${format(check.value, "")}. `}
                            {typeof check.limit === "number" && `${m.limit}: ${format(check.limit, "")}.`}
                          </p>
                        )}
                    </li>
                  );
                })}
              </ul>
            )}
          </div>
        </>
      )}
    </Card>
  );
}
