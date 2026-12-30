"use client";
import Link from "next/link";
import { Sha } from "@/components/sha";
import { useCodeLabel } from "@/features/approvals/labels";
import { formatDateTime, formatRelativeTime } from "@/lib/format";
import { useLocale, useT } from "@/lib/i18n/provider";
import type { RequestView, StudioSnapshot } from "@/lib/studio-client";

export function RequestHistory({ request, snapshot }: { request: RequestView; snapshot: StudioSnapshot }) {
  const t = useT();
  const { locale } = useLocale();
  const label = useCodeLabel();
  const gates = snapshot.gates.filter(
    (gate) => gate.requestId === request.data.request_id && gate.state === "decided",
  );
  return (
    <section className="rounded-xl border border-border bg-card p-5">
      <h2 className="text-base font-semibold">{t("requests.history")}</h2>
      {gates.length === 0 && <p>{t("requests.noHistory")}</p>}
      <ul>
        {gates.map(
          (gate) =>
            gate.state === "decided" && (
              <li
                key={gate.gateRunId}
                className="relative ml-2 border-l border-border py-3 pl-5 text-sm break-words before:absolute before:top-5 before:-left-1 before:size-2 before:rounded-full before:bg-brand"
              >
                <Link
                  className="font-semibold text-foreground no-underline hover:text-link"
                  href={`/approvals/${encodeURIComponent(gate.gateRunId)}`}
                >
                  {label(gate.gate)}
                </Link>{" "}
                ·{" "}
                {gate.gate !== "pr" && (
                  <>
                    {t("requests.revision")} {gate.targetRevision} ·{" "}
                  </>
                )}{" "}
                {gate.decision === "approve" ? t("runs.approved") : t("runs.changesRequested")}
                {gate.gate === "pr" && (
                  <p>
                    PR {gate.approval.pr_number ?? t("noData")} ·{" "}
                    {gate.approval.head_sha && <Sha value={gate.approval.head_sha} />}
                  </p>
                )}
                <p>
                  {gate.actor === "owner" ? t("requests.you") : gate.actor} ·{" "}
                  <time
                    className="text-muted-foreground"
                    dateTime={gate.decidedAt}
                    title={formatDateTime(
                      gate.decidedAt,
                      locale,
                      Intl.DateTimeFormat().resolvedOptions().timeZone,
                    )}
                  >
                    {formatRelativeTime(gate.decidedAt, locale)}
                  </time>
                </p>
                {gate.comment && (
                  <p className="mt-2 rounded-[10px] border border-border bg-sunken p-3">{gate.comment}</p>
                )}
                {request.carryovers
                  .filter((c) => c.data.approval_id === gate.decisionId)
                  .map((c) => (
                    <p key={c.etag}>
                      {t("requests.carried")} <Sha value={c.data.from_base_sha} /> →{" "}
                      <Sha value={c.data.to_base_sha} />
                    </p>
                  ))}
              </li>
            ),
        )}
      </ul>
    </section>
  );
}
