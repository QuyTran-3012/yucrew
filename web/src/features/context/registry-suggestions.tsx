import Link from "next/link";
import { useState } from "react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import type { Suggestion } from "@/lib/agent-management";
import { formatDateTime } from "@/lib/format";
import { messages as fleetMessages } from "@/features/fleet/messages";
import { suggestionMessages } from "./suggestion-messages";

type Props = {
  items: Suggestion[];
  hasMore: boolean;
  disabled: boolean;
  locale: "en" | "vi";
  onMore: () => void;
  onDraft: (item: Suggestion) => void;
  onDismiss: (item: Suggestion) => void;
};
export function RegistrySuggestions({ items, hasMore, disabled, locale, onMore, onDraft, onDismiss }: Props) {
  const [expanded, setExpanded] = useState(false);
  const m = suggestionMessages[locale];
  const visible = items.filter((item) => item.state !== "dismissed" && item.state !== "rejected");
  const rejected = items.filter((item) => item.state === "rejected");
  const format = (value: unknown): string => {
    if (value == null) return m.missing;
    if (typeof value === "number") return value.toLocaleString(locale);
    const levels: Record<string, string> = {
      cheap: fleetMessages[locale].lowCost,
      strong: fleetMessages[locale].strong,
      risk: fleetMessages[locale].byTaskRisk,
      claude: "Claude",
      codex: "Codex",
    };
    return levels[String(value)] ?? String(value);
  };
  const describe = ({ item, change }: Suggestion): string => {
    if (item === "prompt") return format(change.text);
    if (item === "skills") return `${change.action === "remove" ? m.remove : m.add}: ${format(change.skill)}`;
    return Array.isArray(change.value) ? change.value.map(format).join(" → ") : format(change.value);
  };
  // Câu lý do của đề xuất thống kê do màn dựng từ số liệu, vì server chỉ lưu con số.
  const measured = ({ change }: Suggestion): string | null => {
    const stats = change.stats as Record<string, number | string | null> | undefined;
    if (!stats) return null;
    const n = (key: string) => format(stats[key]);
    const text =
      stats.rule === "cli" && Array.isArray(change.value)
        ? m.cliNumbers(
            format(change.value[0]),
            n("passed"),
            format(Number(stats.sample) - Number(stats.otherSample)),
            format(change.value[1]),
            n("otherPassed"),
            n("otherSample"),
          )
        : stats.rule === "tier"
          ? m.tierNumbers(n("passed"), n("sample"))
          : stats.rule === "tokens"
            ? m.tokenNumbers(n("nearLimit"), n("sample"), n("limit"))
            : null;
    const risks: Record<string, string> = m.risks;
    return text && stats.risk ? `${text} ${risks[String(stats.risk)] ?? ""}`.trim() : text;
  };
  const kinds: Record<string, string> = m.kinds;
  const fields: Record<string, string> = m.fields;
  const rejects: Record<string, string> = m.rejects;
  return (
    <section className="space-y-4">
      <p>{m.intro}</p>
      {visible.length === 0 && (
        <Card className="space-y-2 p-5">
          <h3 className="font-semibold">{m.empty}</h3>
          <p>{m.emptyInfo}</p>
        </Card>
      )}
      {visible.map((item) => (
        <Card key={item.id} className="space-y-3 p-5">
          <div className="flex items-center justify-between gap-2">
            <h3 className="font-semibold">
              {fields[item.item] ?? m.change}
              {item.item !== "prompt" && `: ${describe(item)}`}
            </h3>
            {item.state === "drafted" && <Badge>{m.drafted}</Badge>}
            {item.state === "stale" && <Badge>{m.stale}</Badge>}
          </div>
          <p>{item.projectName ? `${m.fromLearn}: ${item.projectName}` : m.statistics}</p>
          {item.reason && <p>{item.reason}</p>}
          {measured(item) && <p>{measured(item)}</p>}
          <p>
            {m.evidence}: {item.evidenceCount} {item.evidence.length > 0 && "· "}
            {item.evidence
              .slice(0, 5)
              .map(
                (e) =>
                  `${kinds[e.kind] ?? e.kind} · ${formatDateTime(e.time, locale, Intl.DateTimeFormat().resolvedOptions().timeZone)}`,
              )
              .join(", ")}
          </p>
          {item.item === "prompt" && (
            <pre
              tabIndex={0}
              className="max-h-60 overflow-auto whitespace-pre-wrap rounded bg-muted p-3 [overflow-wrap:anywhere]"
            >
              {describe(item)}
            </pre>
          )}
          {item.state === "stale" && <p>{m.earlier}</p>}
          {item.state === "open" && (
            <div className="flex gap-2">
              <Button disabled={disabled} onClick={() => onDraft(item)}>
                {m.draft}
              </Button>
              <Button variant="outline" disabled={disabled} onClick={() => onDismiss(item)}>
                {m.dismiss}
              </Button>
            </div>
          )}
        </Card>
      ))}
      {rejected.length > 0 && (
        <>
          <Button variant="link" aria-expanded={expanded} onClick={() => setExpanded(!expanded)}>
            {expanded ? m.hide : `${m.show} ${rejected.length} ${rejected.length === 1 ? m.one : m.rejected}`}
          </Button>
          {expanded &&
            rejected.map((item) => (
              <Card key={item.id} className="space-y-2 p-5">
                <div className="flex items-center justify-between gap-2">
                  <h3 className="font-semibold">{fields[item.item] ?? m.change}</h3>
                  <Badge>{m.rejectedBadge}</Badge>
                </div>
                {item.rejectCode !== "secret" && Object.keys(item.change).length > 0 && (
                  <p className="[overflow-wrap:anywhere]">{describe(item)}</p>
                )}
                <p>{rejects[item.rejectCode ?? ""] ?? item.rejectCode}</p>
              </Card>
            ))}
        </>
      )}
      {hasMore && (
        <Button variant="outline" disabled={disabled} onClick={onMore}>
          {m.more}
        </Button>
      )}
      <p>
        {m.knowledge}{" "}
        <Link className="text-link underline" href="/knowledge">
          Knowledge
        </Link>
        .
      </p>
    </section>
  );
}
