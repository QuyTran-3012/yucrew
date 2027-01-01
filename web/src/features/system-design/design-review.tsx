import type { DesignReview, SystemDesign } from "@/generated/contracts";
import { messages, type SystemDesignLocale } from "./messages";

export function DesignReviewView({
  locale,
  design,
  review,
  notReviewedReason,
  repairRoundExhausted = false,
}: {
  locale: SystemDesignLocale;
  design: SystemDesign;
  review: DesignReview | null;
  notReviewedReason?: string;
  repairRoundExhausted?: boolean;
}) {
  const m = messages[locale];
  const findings = review?.findings.toSorted((a, b) => {
    if (a.level === b.level) return 0;
    return a.level === "must_fix" ? -1 : 1;
  });
  const mustFix = findings?.some((finding) => finding.level === "must_fix") ?? false;
  const designPartNames = new Map<string, string>([
    ...design.stack.map((part) => [part.id, part.name] as const),
    ...design.components.map((part) => [part.id, part.name] as const),
    ...design.connections.map((part) => [part.id, part.description] as const),
    ...design.data.map((part) => [part.id, part.name] as const),
    ...design.data.flatMap((table) =>
      table.fields.map((part) => [part.id, `${table.name}: ${part.name}`] as const),
    ),
    ...design.data.flatMap((table) =>
      table.relations.map((part) => [part.id, `${table.name}: ${part.description}`] as const),
    ),
    ...design.api.map((part) => [part.id, `${part.method} ${part.path}`] as const),
    ...design.layout.map((part) => [part.id, part.path] as const),
    ...design.decisions.map((part) => [part.id, part.choice] as const),
    ...design.assumptions.map((part) => [part.id, part.text] as const),
  ]);

  return (
    <section
      aria-labelledby="design-review-title"
      className="min-w-0 space-y-3 rounded-xl border border-border bg-card p-4 wrap-anywhere"
    >
      <h2 id="design-review-title" className="text-base font-semibold">
        {m.review}
      </h2>
      {!review ? (
        <div role="status" className="space-y-1 rounded-lg border border-warning p-3">
          <p className="font-medium">{m.notReviewed}</p>
          {notReviewedReason && <p className="text-sm text-muted-foreground">{notReviewedReason}</p>}
          <p className="text-sm text-muted-foreground">{m.noReviewResult}</p>
        </div>
      ) : (
        <>
          {review.same_cli && (
            <div role="status" className="space-y-1 rounded-lg border border-warning p-3">
              <p className="font-medium">{m.sameAi}</p>
              <p className="text-sm text-muted-foreground">{m.sameAiReason}</p>
            </div>
          )}
          {repairRoundExhausted && mustFix && (
            <p role="status" className="rounded-lg border border-warning p-3 text-sm">
              {m.openAfterRepair}
            </p>
          )}
          {findings && findings.length > 0 ? (
            <ol className="space-y-3">
              {findings.map((finding) => (
                <li key={finding.id} className="min-w-0 rounded-lg border border-border p-3">
                  <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
                    <span className="font-semibold">
                      {finding.level === "must_fix" ? m.mustFix : m.consider}
                    </span>
                    <span className="text-sm text-muted-foreground">
                      {m.findingPart}: {designPartNames.get(finding.section) ?? m.noData}
                    </span>
                  </div>
                  <p className="mt-2 text-sm">{finding.reason}</p>
                  <p className="mt-2 text-sm text-muted-foreground">
                    {m.suggestion}: {finding.suggestion}
                  </p>
                </li>
              ))}
            </ol>
          ) : (
            <p className="text-sm text-muted-foreground">{m.noFindings}</p>
          )}
        </>
      )}
    </section>
  );
}
