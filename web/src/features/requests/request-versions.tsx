"use client";
import { useCodeLabel } from "@/features/approvals/labels";
import { formatDateTime, formatRelativeTime } from "@/lib/format";
import { useLocale, useT } from "@/lib/i18n/provider";
import type { RequestView, StudioSnapshot } from "@/lib/studio-client";
import { designChanges, planChanges } from "./revision-diff";

export function RequestVersions({ request, snapshot }: { request: RequestView; snapshot: StudioSnapshot }) {
  const t = useT();
  const { locale } = useLocale();
  const label = useCodeLabel();
  const zone = Intl.DateTimeFormat().resolvedOptions().timeZone;
  const decision = (kind: "plan" | "design", revision: number) =>
    snapshot.gates.find(
      (gate) =>
        gate.requestId === request.data.request_id &&
        gate.gate === kind &&
        gate.targetRevision === revision &&
        gate.state === "decided",
    );
  return (
    <section className="rounded-xl border border-border bg-card p-5">
      <h2 className="text-base font-semibold">{t("requests.versions")}</h2>
      {!request.plans.length && !request.designs.length && <p>{t("requests.noVersions")}</p>}
      <ul>
        {request.plans.map((plan, index) => {
          const gate = decision("plan", plan.revision);
          const previous = request.plans[index - 1];
          const changes = previous ? planChanges(previous.data.tasks, plan.data.tasks) : null;
          return (
            <li
              className="relative ml-2 border-l border-border py-3 pl-5 text-sm break-words before:absolute before:top-5 before:-left-1 before:size-2 before:rounded-full before:bg-brand"
              key={`plan-${plan.revision}`}
            >
              <h3 className="font-semibold">
                {t("requests.plan")} · {t("requests.revision")} {plan.revision}
              </h3>
              <time
                className="text-muted-foreground"
                dateTime={plan.createdAt}
                title={formatDateTime(plan.createdAt, locale, zone)}
              >
                {formatRelativeTime(plan.createdAt, locale)}
              </time>
              {gate?.state === "decided" && (
                <p>{gate.decision === "approve" ? t("runs.approved") : t("runs.changesRequested")}</p>
              )}
              {gate?.state === "decided" && gate.comment && (
                <p className="mt-2 rounded-[10px] border border-border bg-sunken p-3">{gate.comment}</p>
              )}
              {changes && (
                <>
                  {changes.added.length > 0 && (
                    <p>
                      {t("approvals.added")}: {changes.added.join(", ")}
                    </p>
                  )}
                  {changes.removed.length > 0 && (
                    <p>
                      {t("approvals.removed")}: {changes.removed.join(", ")}
                    </p>
                  )}
                  {changes.changed.length > 0 && (
                    <p>
                      {t("approvals.modified")}:{" "}
                      {changes.changed.map((change) => `${change.key} · ${label(change.field)}`).join(", ")}
                    </p>
                  )}
                  {!changes.added.length && !changes.removed.length && !changes.changed.length && (
                    <p>{t("requests.nothingChanged")}</p>
                  )}
                </>
              )}
            </li>
          );
        })}
        {request.designs.map((design, index) => {
          const gate = decision("design", design.revision);
          const previous = request.designs[index - 1];
          const changes = previous
            ? designChanges(
                snapshot.artifacts.filter((artifact) => previous.artifactIds.includes(artifact.data.id)),
                snapshot.artifacts.filter((artifact) => design.artifactIds.includes(artifact.data.id)),
              )
            : null;
          const changed = changes
            ? [
                ...changes.tokens.map((name) => `${t("approvals.tokens")} · ${name}`),
                ...changes.components.map((name) => `${t("approvals.components")} · ${name}`),
                ...changes.screenshots.map((name) => `${t("approvals.images")} · ${name}`),
                ...(changes.spec ? [t("approvals.spec")] : []),
              ]
            : [];
          return (
            <li
              className="relative ml-2 border-l border-border py-3 pl-5 text-sm break-words before:absolute before:top-5 before:-left-1 before:size-2 before:rounded-full before:bg-brand"
              key={`design-${design.revision}`}
            >
              <h3 className="font-semibold">
                {label("design")} · {t("requests.revision")} {design.revision}
              </h3>
              <time
                className="text-muted-foreground"
                dateTime={design.createdAt}
                title={formatDateTime(design.createdAt, locale, zone)}
              >
                {formatRelativeTime(design.createdAt, locale)}
              </time>
              {gate?.state === "decided" && (
                <p>{gate.decision === "approve" ? t("runs.approved") : t("runs.changesRequested")}</p>
              )}
              {gate?.state === "decided" && gate.comment && (
                <p className="mt-2 rounded-[10px] border border-border bg-sunken p-3">{gate.comment}</p>
              )}
              {design.feedback && !snapshot.gates.some((item) => item.comment === design.feedback) && (
                <p>{design.feedback}</p>
              )}
              {changes && (
                <p>
                  {changed.length
                    ? `${t("approvals.modified")}: ${changed.join(", ")}`
                    : t("requests.nothingChanged")}
                </p>
              )}
            </li>
          );
        })}
      </ul>
    </section>
  );
}
