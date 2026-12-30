"use client";
import { parseComparisonKey } from "@/lib/comparison-key";
import Link from "next/link";
import { AlertTriangle, ChevronRight, FileText, GitPullRequest, Layers } from "lucide-react";
import { IconTile } from "@/components/icon-tile";
import { TimeAgo } from "@/components/time-ago";
import { useT } from "@/lib/i18n/provider";
import { pendingGates, type GateView, type StudioSnapshot } from "@/lib/studio-client";

function gateIcon(gate: GateView) {
  if (gate.gate === "plan") return { icon: FileText, tone: "brand" as const };
  if (gate.gate === "design") return { icon: Layers, tone: "info" as const };
  return { icon: GitPullRequest, tone: "success" as const };
}

export function Queue({ snapshot }: { snapshot: StudioSnapshot }) {
  const t = useT();
  const gates = pendingGates(snapshot).sort((a, b) => a.openedAt.localeCompare(b.openedAt));
  const issues = snapshot.requests.filter(
    (r) =>
      r.data.status === "failed" ||
      r.data.status === "blocked" ||
      gates.some((g) => g.requestId === r.data.request_id && g.blockers.includes("blocking_findings")),
  );
  const history = snapshot.artifacts.filter((a) => {
    if (a.content.kind !== "security") return false;
    const latest = snapshot.artifacts
      .filter((other) => other.data.request_id === a.data.request_id && other.content.kind === "security")
      .sort((x, y) => y.data.created_at.localeCompare(x.data.created_at))[0];
    return a.content.value.findings.some((f) => f.status !== "open" || latest !== a);
  });
  const card = "min-w-0 rounded-[14px] border border-border bg-card p-5";

  return (
    <>
      <section className={card}>
        <div className="mb-4 flex items-center justify-between gap-3">
          <h2 className="text-base font-semibold">{t("overview.queue")}</h2>
          <span className="rounded-md bg-warning-surface px-2 py-1 text-xs font-medium text-warning">
            {t("overview.pending", { count: gates.length })}
          </span>
        </div>
        {gates.length ? (
          <ul className="divide-y divide-border">
            {gates.map((g) => {
              const request = snapshot.requests.find((item) => item.data.request_id === g.requestId);
              const pr = snapshot.artifacts.findLast(
                (a) => a.data.request_id === g.requestId && a.content.kind === "pr",
              );
              const design = snapshot.artifacts.findLast(
                (a) => a.data.request_id === g.requestId && a.content.kind === "design_check",
              );
              const plan = request?.plans.find((item) => item.revision === g.targetRevision);
              const checks = snapshot.prChecks.filter(
                (check) => check.requestId === g.requestId && check.headSha === request?.headSha,
              );
              const passed = checks.filter((check) => check.passed).length;
              const meta =
                g.gate === "plan"
                  ? plan
                    ? `v${plan.revision} · ${t("overview.tasks", { count: plan.data.tasks.length })} · ${t("overview.files", { count: new Set(plan.data.tasks.flatMap((task) => task.allowed_files)).size })}`
                    : t("overview.noData")
                  : g.gate === "design"
                    ? design?.content.kind === "design_check"
                      ? `v${g.targetRevision} · ${[...new Set(design.content.value.screenshots.map((shot) => parseComparisonKey(shot.comparison_key)?.viewport.split("x")[0] ?? "?"))].join(" / ")} px`
                      : t("overview.noData")
                    : pr?.content.kind === "pr"
                      ? `#${pr.content.value.number} · ${pr.content.value.head_sha.slice(0, 7)} · ${checks.length ? `${passed}/${checks.length}` : t("overview.noData")}`
                      : t("overview.noData");
              const kind = gateIcon(g);
              return (
                <li key={g.gateRunId}>
                  <Link
                    className="group -mx-2 flex min-w-0 items-center gap-3 rounded-lg px-2 py-3 no-underline hover:bg-muted"
                    href={`/approvals/${encodeURIComponent(g.gateRunId)}`}
                  >
                    <IconTile icon={kind.icon} tone={kind.tone} />
                    <span className="min-w-0 flex-1">
                      <span className="block text-sm font-semibold [overflow-wrap:anywhere]">
                        {t(`approvals.${g.gate}`)} · {request?.data.key ?? t("overview.noData")}
                      </span>
                      <span className="block text-xs text-muted-foreground [overflow-wrap:anywhere]">
                        {meta}
                      </span>
                      <span className="block text-xs text-muted-foreground">
                        <TimeAgo value={g.openedAt} compact />
                      </span>
                    </span>
                    <ChevronRight aria-hidden="true" size={18} className="shrink-0 text-muted-foreground" />
                  </Link>
                </li>
              );
            })}
          </ul>
        ) : (
          <p className="text-sm text-muted-foreground">{t("overview.none")}</p>
        )}
        <Link
          className="mt-3 flex h-10 items-center justify-center rounded-lg border border-border text-sm font-medium no-underline hover:bg-muted"
          href="/approvals"
        >
          {t("overview.viewApprovals")}
        </Link>
      </section>
      <section className={card}>
        <h2 className="mb-4 text-base font-semibold">{t("overview.issues")}</h2>
        {issues.length || history.length ? (
          <ul>
            {issues.map((request) => {
              const gate = gates.find(
                (g) => g.requestId === request.data.request_id && g.blockers.includes("blocking_findings"),
              );
              const latestSecurity = snapshot.artifacts
                .filter((a) => a.data.request_id === request.data.request_id && a.content.kind === "security")
                .sort((a, b) => b.data.created_at.localeCompare(a.data.created_at))[0];
              const finding =
                latestSecurity?.content.kind === "security"
                  ? ["critical", "high"]
                      .map((severity) =>
                        latestSecurity.content.kind === "security"
                          ? latestSecurity.content.value.findings.find(
                              (item) => item.status === "open" && item.severity === severity,
                            )
                          : undefined,
                      )
                      .find(Boolean)
                  : undefined;
              const severity =
                finding?.severity === "critical"
                  ? t("overview.severity.critical")
                  : t("overview.severity.high");
              return (
                <li key={request.data.key}>
                  <Link
                    className="group flex min-w-0 items-center gap-3 rounded-xl border border-danger bg-danger-surface p-3 no-underline hover:bg-danger-surface"
                    href={
                      gate
                        ? `/approvals/${encodeURIComponent(gate.gateRunId)}#evidence`
                        : `/runs/${encodeURIComponent(request.data.key)}`
                    }
                  >
                    <AlertTriangle aria-hidden="true" className="shrink-0 text-danger" size={18} />
                    <span className="min-w-0 flex-1">
                      <span className="flex flex-wrap items-center gap-2 text-sm font-semibold">
                        {finding ? t("overview.security") : t("overview.failed")}
                        {finding ? (
                          <span className="rounded-md border border-danger px-2 py-0.5 text-xs font-medium text-danger">
                            {severity}
                          </span>
                        ) : null}
                      </span>
                      <span className="block text-xs text-danger [overflow-wrap:anywhere]">
                        {request.data.key} · {request.title}
                      </span>
                    </span>
                    <ChevronRight aria-hidden="true" size={18} className="shrink-0 text-danger" />
                  </Link>
                </li>
              );
            })}
            {history.map((artifact) => {
              const request = snapshot.requests.find((r) => r.data.request_id === artifact.data.request_id);
              return request ? (
                <li key={artifact.data.id} className="mt-3 border-t border-border">
                  <Link
                    className="block py-3 text-xs text-muted-foreground no-underline hover:text-foreground"
                    href={`/runs/${encodeURIComponent(request.data.key)}`}
                  >
                    {request.data.key} · {t("overview.history")}
                  </Link>
                </li>
              ) : null;
            })}
          </ul>
        ) : (
          <p className="text-sm text-muted-foreground">{t("overview.none")}</p>
        )}
      </section>
    </>
  );
}
