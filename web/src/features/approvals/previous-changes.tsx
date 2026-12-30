import { designChanges, planChanges } from "@/features/requests/revision-diff";
import { useT } from "@/lib/i18n/provider";
import { useCodeLabel } from "./labels";
import { TextList, type ReviewData } from "./evidence";

export function PreviousChanges({ review }: { review: ReviewData }) {
  const t = useT();
  const label = useCodeLabel();
  const { gate, request, snapshot } = review;
  if (gate.state !== "pending" || gate.gate === "pr") return null;
  const versions = gate.gate === "plan" ? request.plans : request.designs;
  const index = versions.findIndex((version) => version.revision === gate.targetRevision);
  if (index < 1) return null;
  const previousRevision = versions[index - 1].revision;
  const feedback = snapshot.gates.findLast(
    (item) =>
      item.requestId === gate.requestId &&
      item.gate === gate.gate &&
      item.targetRevision === previousRevision &&
      item.state === "decided" &&
      item.decision === "request_changes",
  )?.comment;
  let added: string[] = [];
  let removed: string[] = [];
  let changed: string[] = [];
  if (gate.gate === "plan") {
    const old = request.plans[index - 1];
    const current = request.plans[index];
    const diff = planChanges(old.data.tasks, current.data.tasks);
    added = diff.added;
    removed = diff.removed;
    changed = diff.changed.map((item) => `${item.key} · ${label(item.field)}`);
  } else {
    const old = request.designs[index - 1];
    const current = request.designs[index];
    const diff = designChanges(
      snapshot.artifacts.filter((item) => old.artifactIds.includes(item.data.id)),
      snapshot.artifacts.filter((item) => current.artifactIds.includes(item.data.id)),
    );
    changed = [
      ...diff.tokens.map((name) => `${t("approvals.tokens")} · ${name}`),
      ...diff.components.map((name) => `${t("approvals.components")} · ${name}`),
      ...diff.screenshots.map((name) => `${t("approvals.images")} · ${name}`),
      ...(diff.spec ? [t("approvals.spec")] : []),
    ];
  }
  return (
    <section
      aria-label={t("approvals.changed")}
      className="space-y-3 rounded-lg border border-border bg-card p-5 text-sm"
    >
      <h2 className="text-base font-semibold">{t("approvals.changed")}</h2>
      {feedback && (
        <>
          <h3>{t("approvals.previousComment")}</h3>
          <blockquote className="whitespace-pre-wrap rounded-[10px] border border-border bg-sunken p-3">
            {feedback}
          </blockquote>
        </>
      )}
      {gate.gate === "plan" && (
        <>
          <div className="grid grid-cols-[minmax(100px,1fr)_2fr] gap-3">
            <h3 className="text-muted-foreground">{t("approvals.added")}</h3>
            <TextList items={added} />
          </div>
          <div className="grid grid-cols-[minmax(100px,1fr)_2fr] gap-3">
            <h3 className="text-muted-foreground">{t("approvals.removed")}</h3>
            <TextList items={removed} />
          </div>
        </>
      )}
      <div className="grid grid-cols-[minmax(100px,1fr)_2fr] gap-3">
        <h3 className="text-muted-foreground">{t("approvals.modified")}</h3>
        <TextList items={changed} />
      </div>
    </section>
  );
}
