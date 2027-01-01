import { Button } from "@/components/ui/button";
import { useState, type ReactNode } from "react";
import type { ArtifactData, DeliveryView, GateView, RequestView, StudioSnapshot } from "@/lib/studio-client";
import { useT } from "@/lib/i18n/provider";
import { Textarea } from "@/components/ui/textarea";
export type ReviewData = {
  snapshot: StudioSnapshot;
  request: RequestView;
  gate: GateView;
  /** undefined: đang tải; null: không tải được. */
  delivery?: DeliveryView | null;
};
export function artifact<K extends ArtifactData["kind"]>(review: ReviewData, kind: K, name?: string) {
  const value = review.snapshot.artifacts.findLast(
    (a) =>
      a.data.request_id === review.request.data.request_id &&
      a.content.kind === kind &&
      (!name || a.data.kind === name) &&
      a.data.created_at <= review.gate.openedAt &&
      (review.gate.gate !== "pr" ||
        a.data.head_sha ===
          (review.gate.state === "decided" ? review.gate.approval.head_sha : review.request.headSha)),
  );
  if (value?.content.kind === kind) return value.content;
  return undefined;
}
export function reviewedPlan(review: ReviewData) {
  if (review.gate.gate === "plan")
    return review.request.plans.find((p) => p.data.digest === review.gate.digest);
  return review.request.plans.findLast((p) => p.createdAt <= review.gate.openedAt);
}
export function systemDesignEvidence(review: ReviewData) {
  const digest = reviewedPlan(review)?.data.design_digest;
  if (!digest) return null;
  const design = review.snapshot.artifacts.findLast(
    (a) =>
      a.data.request_id === review.request.data.request_id &&
      a.content.kind === "system_design" &&
      // The plan carries the digest of the normalised design, not of the stored file: match by time.
      a.data.created_at <= review.gate.openedAt,
  );
  if (design?.content.kind !== "system_design") return null;
  const checked = review.snapshot.artifacts.findLast(
    (a) =>
      a.data.request_id === review.request.data.request_id &&
      a.content.kind === "system_design_review" &&
      a.content.value.design_digest === digest &&
      a.data.created_at <= review.gate.openedAt,
  );
  return {
    artifactId: design.data.id,
    design: design.content.value,
    review: checked?.content.kind === "system_design_review" ? checked.content.value : null,
  };
}
export function Section({
  title,
  id,
  children,
  action,
}: {
  title: string;
  id?: string;
  children: ReactNode;
  action?: ReactNode;
}) {
  return (
    <section
      id={id}
      tabIndex={id ? -1 : undefined}
      className="scroll-mt-8 min-w-0 space-y-4 rounded-[14px] border border-border bg-card p-5"
    >
      <div className="flex items-center justify-between gap-3">
        <h2 className="text-base font-semibold">{title}</h2>
        {action}
      </div>
      {children}
    </section>
  );
}
export function Empty() {
  const t = useT();
  return <p className="text-sm text-muted-foreground">{t("approvals.noData")}</p>;
}
export function TextList({ items }: { items: readonly React.ReactNode[] }) {
  const t = useT();
  return items.length ? (
    <ul className="list-inside list-disc space-y-2 [overflow-wrap:anywhere]">
      {items.map((item, i) => (
        <li key={i}>{item}</li>
      ))}
    </ul>
  ) : (
    <p className="text-sm text-muted-foreground">{t("approvals.none")}</p>
  );
}
export function NodeComment({
  name,
  value,
  onChange,
  disabled,
}: {
  name: string;
  value: string;
  onChange(value: string): void;
  disabled: boolean;
}) {
  const t = useT();
  const [open, setOpen] = useState(false);
  if (!open && !value)
    return (
      <Button
        variant="link"
        type="button"
        aria-label={`${t("approvals.addComment")} · ${name}`}
        className="text-sm"
        onClick={() => setOpen(true)}
      >
        {t("approvals.addComment")}
      </Button>
    );
  return (
    <label className="block space-y-2 text-sm">
      <span className="block">{t("approvals.nodeComment", { name })}</span>
      <Textarea
        className="block w-full"
        value={value}
        disabled={disabled}
        onChange={(e) => onChange(e.target.value)}
      />
    </label>
  );
}
export type EvidenceProps = {
  review: ReviewData;
  comments: Record<string, string>;
  onComment(name: string, value: string): void;
  disabled: boolean;
};
