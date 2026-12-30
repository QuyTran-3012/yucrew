"use client";
import type { ReactNode } from "react";
import { PageTabs } from "@/components/page-tabs";
import { Table, TableRow, TableHead, TableCell } from "@/components/ui/table";

import { Select, SelectField } from "@/components/ui/select";
import { useState } from "react";
import { routeReason } from "@/lib/route-codes";
import { DependencyGraph } from "./dependency-graph";
import { OutsideLibraryList } from "./outside-library";
import { useT, useLocale } from "@/lib/i18n/provider";
import { registry, workflowLabel } from "@/lib/registry";
import { formatTokens } from "@/lib/format";
import { Button } from "@/components/ui/button";
import { Sha } from "@/components/sha";
import { SimulatedAction } from "@/components/simulated-badge";
import {
  Empty,
  Section,
  TextList,
  NodeComment,
  artifact,
  reviewedPlan,
  type EvidenceProps,
} from "./evidence";
export function PlanEvidence({
  review,
  comments,
  onComment,
  disabled,
  lead,
}: EvidenceProps & { lead?: ReactNode }) {
  const t = useT();
  const { locale } = useLocale();
  const plan = reviewedPlan(review)?.data;
  const [dropped, setDropped] = useState("");
  const acceptance = artifact(review, "acceptance");
  const context = artifact(review, "context_pack");
  const requirements = artifact(review, "text", "requirements");
  if (!plan)
    return (
      <>
        {lead}
        <Empty />
      </>
    );
  const removed = new Set(dropped ? [dropped] : []);
  let changed = true;
  while (changed) {
    changed = false;
    for (const task of plan.tasks)
      if (!removed.has(task.key) && task.depends_on.some((key) => removed.has(key))) {
        removed.add(task.key);
        changed = true;
      }
  }
  const uncovered =
    acceptance?.kind === "acceptance"
      ? acceptance.value.criteria
          .filter(
            (c) =>
              plan.tasks.some((task) => task.criteria.includes(c.id)) &&
              !plan.tasks.some((task) => !removed.has(task.key) && task.criteria.includes(c.id)),
          )
          .map((c) => `${c.id} · ${c.text}`)
      : [];
  const impacted = plan.tasks
    .filter((task) => removed.has(task.key))
    .map((task) => `${task.key} · ${task.title}`);
  const files = new Set(plan.tasks.flatMap((task) => task.allowed_files));
  const estimates = plan.tasks.map(
    (task) =>
      review.snapshot.tasks.find(
        (row) => row.data.request_id === review.request.data.request_id && row.data.key === task.key,
      )?.tokenEstimate.value ?? null,
  );
  const estimate = estimates.some((v) => v === null)
    ? null
    : estimates.reduce<number>((sum, v) => sum + (v ?? 0), 0);
  const missing =
    acceptance?.kind === "acceptance"
      ? acceptance.value.criteria.filter((c) => !plan.tasks.some((task) => task.criteria.includes(c.id)))
          .length
      : 0;
  return (
    <>
      <OutsideLibraryList items={plan.outside_library} />
      <PageTabs
        label={t("approvals.evidence")}
        tabs={[
          {
            id: "overview",
            label: t("approvals.tabOverview"),
            content: (
              <>
                {lead}
                <Section title={t("approvals.workflow")}>
                  <p>{workflowLabel(plan.workflow)}</p>
                  <p>
                    {t("approvals.estimate")}: {formatTokens(estimate, locale)} /{" "}
                    {formatTokens(registry.workflows[plan.workflow]?.budget?.max_tokens ?? null, locale)}
                  </p>
                  {plan.baseline_digest && (
                    <p>
                      {t("approvals.baseline")}: <Sha value={plan.baseline_digest} />
                    </p>
                  )}
                </Section>
                {(review.gate.runtime || review.gate.enabledClis != null) && (
                  <Section title={t("approvals.runtime")}>
                    {review.gate.enabledClis != null && (
                      <>
                        {review.gate.enabledClis.length ? (
                          <p>
                            {t("approvals.allowedClis")}:{" "}
                            {review.gate.enabledClis
                              .map((cli) => (cli === "claude" ? "Claude" : cli === "codex" ? "Codex" : cli))
                              .join(", ")}
                          </p>
                        ) : (
                          <p>{t("approvals.noEnabledClis")}</p>
                        )}
                        <p className="text-xs text-muted-foreground">{t("approvals.laterCli")}</p>
                      </>
                    )}
                    {review.gate.runtime && (
                      <>
                        <p>
                          {t("approvals.runtimeCli")}: {review.gate.runtime.cli}
                        </p>
                        <p>
                          {review.gate.runtime.available
                            ? t("approvals.runtimeAvailable")
                            : review.gate.runtime.reason
                              ? routeReason(review.gate.runtime.reason, locale)
                              : t("approvals.noData")}
                        </p>
                      </>
                    )}
                  </Section>
                )}
              </>
            ),
          },
          {
            id: "tasks",
            label: t("approvals.tabTasks"),
            content: (
              <>
                {" "}
                <Section title={t("approvals.tasks")}>
                  <ol className="space-y-5">
                    {plan.tasks.map((task) => (
                      <li
                        id={`task-${task.key}`}
                        key={task.key}
                        className="space-y-3 rounded-[10px] border border-border p-4 text-sm"
                      >
                        <div className="flex flex-wrap items-start justify-between gap-2">
                          <h3 className="font-semibold">
                            {task.key} · {task.title}
                          </h3>
                          <span
                            className={`rounded px-2 py-1 text-xs ${task.risk === "high" ? "bg-danger-surface text-danger" : task.risk === "med" ? "bg-warning-surface text-warning" : "bg-secondary text-muted-foreground"}`}
                          >
                            {t("approvals.risk")}: {t(`approvals.${task.risk}`)}
                          </span>
                        </div>
                        <p className="text-muted-foreground">{task.goal}</p>
                        <dl className="space-y-3">
                          <div>
                            <dt className="mb-1 text-xs text-muted-foreground">{t("approvals.files")}</dt>
                            <dd>
                              {task.allowed_files.length ? (
                                <ul className="rounded-[10px] border border-border bg-sunken p-3 font-mono text-xs [overflow-wrap:anywhere]">
                                  {task.allowed_files.map((file) => (
                                    <li key={file}>{file}</li>
                                  ))}
                                </ul>
                              ) : (
                                <Empty />
                              )}
                            </dd>
                          </div>
                          <div>
                            <dt className="mb-1 text-xs text-muted-foreground">{t("approvals.commands")}</dt>
                            <dd>
                              {task.tests.length ? (
                                <ul className="rounded-[10px] border border-border bg-sunken p-3 font-mono text-xs [overflow-wrap:anywhere]">
                                  {task.tests.map((command) => (
                                    <li key={command}>{command}</li>
                                  ))}
                                </ul>
                              ) : (
                                <Empty />
                              )}
                            </dd>
                          </div>
                          <div className="flex flex-wrap gap-2">
                            <dt className="text-xs text-muted-foreground">{t("approvals.skills")}</dt>
                            <dd>
                              <ul className="flex flex-wrap gap-3">
                                {task.skills.map((skill) => (
                                  <li key={`${skill.id}-${skill.cli}`}>
                                    {skill.id} · {skill.cli} · {skill.reason}
                                  </li>
                                ))}
                              </ul>
                              {!task.skills.length && <Empty />}
                            </dd>
                          </div>
                        </dl>
                        <NodeComment
                          name={task.key}
                          value={comments[task.key] ?? ""}
                          onChange={(value) => onComment(task.key, value)}
                          disabled={disabled}
                        />
                      </li>
                    ))}
                  </ol>
                </Section>
                <Section title={t("approvals.dependencies")}>
                  <div className="grid gap-4 xl:grid-cols-2">
                    <DependencyGraph plan={plan} />
                    <ul className="space-y-3">
                      {plan.tasks.map((task) => (
                        <li key={task.key}>
                          {task.key} ← {task.depends_on.join(", ") || t("approvals.none")}
                        </li>
                      ))}
                    </ul>
                  </div>
                  <SelectField label={t("approvals.drop")} layout="stacked">
                    <Select className="w-full" value={dropped} onChange={(e) => setDropped(e.target.value)}>
                      <option value="">{t("approvals.selectTask")}</option>
                      {plan.tasks.map((task) => (
                        <option key={task.key} value={task.key}>
                          {task.key} · {task.title}
                        </option>
                      ))}
                    </Select>
                  </SelectField>
                  <p className="text-sm text-muted-foreground">{t("approvals.analysisOnly")}</p>
                  {dropped && (
                    <>
                      <h3 className="font-medium">{t("approvals.dependents")}</h3>
                      <TextList items={impacted} />
                      <h3 className="font-medium">{t("approvals.uncovered")}</h3>
                      <TextList items={uncovered} />
                      <div className="flex flex-wrap items-center gap-2">
                        <Button
                          variant="outline"
                          disabled={disabled}
                          onClick={() =>
                            onComment(
                              t("approvals.drop"),
                              `${dropped}\n${t("approvals.dependents")}: ${impacted.join(", ")}\n${t("approvals.uncovered")}: ${uncovered.join(", ")}`,
                            )
                          }
                        >
                          {t("approvals.addImpact")}
                        </Button>
                        <SimulatedAction />
                      </div>
                    </>
                  )}
                </Section>
                <Section title={t("approvals.tree")}>
                  {context?.kind === "context_pack" ? (
                    <ul className="space-y-2 font-mono text-sm [overflow-wrap:anywhere]">
                      {[...new Set([...context.value.tree, ...files])].sort().map((path) => (
                        <li key={path}>
                          {files.has(path) ? (
                            <span className="text-warning">+ {t("approvals.touched")} · </span>
                          ) : null}
                          {path}
                        </li>
                      ))}
                    </ul>
                  ) : (
                    <Empty />
                  )}
                </Section>
              </>
            ),
          },
          {
            id: "sources",
            label: t("approvals.tabSources"),
            attention: { count: missing, label: t("approvals.itemsAttention") },
            anchors: ["criteria"],
            content: (
              <>
                {" "}
                <Section title={t("approvals.criteria")} id="criteria">
                  {acceptance?.kind === "acceptance" ? (
                    <div
                      role="region"
                      aria-label={t("approvals.criteria")}
                      tabIndex={0}
                      className="overflow-auto"
                    >
                      <Table stacked className="w-full text-left text-sm">
                        <thead role="rowgroup">
                          <TableRow className="h-11 border-b border-border">
                            {["approvals.criteria", "approvals.check", "approvals.expected"].map((key) => (
                              <TableHead
                                key={key}
                                scope="col"
                                className="p-2 text-xs font-normal text-muted-foreground"
                              >
                                {t(
                                  key === "approvals.criteria"
                                    ? "approvals.criteria"
                                    : key === "approvals.check"
                                      ? "approvals.check"
                                      : "approvals.expected",
                                )}
                              </TableHead>
                            ))}
                          </TableRow>
                        </thead>
                        <tbody role="rowgroup">
                          {acceptance.value.criteria.map((c) => (
                            <TableRow key={c.id} className="h-auto border-b border-border align-top">
                              <TableHead scope="row" className="p-2 text-left font-normal">
                                {c.id} · {c.text}
                              </TableHead>
                              <TableCell label={t("approvals.check")} className="p-2">
                                <p>
                                  {c.test
                                    ? `${c.test.suite} · ${c.test.test_id}`
                                    : c.metric
                                      ? `${c.metric.measurement_scope} ${c.metric.comparator} ${c.metric.threshold} ${c.metric.unit}`
                                      : c.manual?.observation}
                                </p>
                                <p>{c.evidence_source}</p>
                              </TableCell>
                              <TableCell label={t("approvals.expected")} className="p-2">
                                {c.expected}
                              </TableCell>
                            </TableRow>
                          ))}
                        </tbody>
                      </Table>
                    </div>
                  ) : (
                    <Empty />
                  )}
                </Section>
                <Section title={t("approvals.requirements")}>
                  {requirements?.kind === "text" ? (
                    <p className="whitespace-pre-wrap">{requirements.value}</p>
                  ) : (
                    <Empty />
                  )}
                </Section>
              </>
            ),
          },
        ]}
      />
    </>
  );
}
