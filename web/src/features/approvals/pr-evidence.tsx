"use client";
import type { ReactNode } from "react";
import { PageTabs } from "@/components/page-tabs";
import { Table, TableRow, TableHead, TableCell } from "@/components/ui/table";
import { useStudio } from "@/lib/studio-provider";
import { QaEvidence, qaFailures } from "./qa-evidence";
import { CheckCircle2, XCircle } from "lucide-react";
import { useT, useLocale } from "@/lib/i18n/provider";
import { DiffViewer } from "./diff-viewer";
import { useCodeLabel } from "./labels";
import { EvidenceLink } from "./evidence-link";
import { Sha } from "@/components/sha";
import { artifact, Empty, Section, TextList, type ReviewData } from "./evidence";
import { mergeReasonText, mergeStatusSentence } from "../runs/merge-status";
export function PrEvidence({ review, lead }: { review: ReviewData; lead?: ReactNode }) {
  const t = useT();
  const label = useCodeLabel();
  const { locale } = useLocale();
  const { client, projectId } = useStudio();
  const acceptance = artifact(review, "acceptance");
  const pr = artifact(review, "pr");
  const verify = artifact(review, "verify");
  const evidence = artifact(review, "evidence");
  const qa = artifact(review, "browser_qa");
  const security = artifact(review, "security");
  const result = artifact(review, "review");
  const head =
    pr?.kind === "pr"
      ? pr.value.head_sha
      : review.gate.state === "decided"
        ? review.gate.approval.head_sha
        : review.request.headSha;
  const diff = review.snapshot.diffs.findLast(
    (d) => d.requestId === review.request.data.request_id && d.headSha === head,
  );
  const checks = review.snapshot.prChecks.filter(
    (c) => c.requestId === review.request.data.request_id && c.headSha === head,
  );
  const current = review.snapshot.requests.find((r) => r.data.request_id === review.request.data.request_id);
  const failedSuites =
    verify?.kind === "verify"
      ? verify.value.suites.filter((suite) => suite.failed > 0 || suite.executed < 1).length
      : 0;
  // Số việc cần xem trong tab Kiểm chứng: hiện ra cả khi tab chưa mở.
  const attention = [
    failedSuites || (verify?.kind === "verify" && !verify.value.passed ? 1 : 0),
    evidence?.kind === "evidence" ? evidence.value.criteria.filter((c) => c.result !== "pass").length : 0,
    qa?.kind === "browser_qa" ? qaFailures(qa.value) : 0,
    security?.kind === "security"
      ? security.value.findings.filter(
          (f) => f.status === "open" && (f.severity === "high" || f.severity === "critical"),
        ).length
      : 0,
  ].reduce((sum, count) => sum + count, 0);
  return (
    <PageTabs
      label={t("approvals.evidence")}
      tabs={[
        {
          id: "overview",
          label: t("approvals.tabOverview"),
          anchors: ["review", "merge-protection"],
          attention: {
            count:
              (result?.kind === "review" ? result.value.must_fix.length : 0) +
              checks.filter((check) => !check.passed).length,
            label: t("approvals.itemsAttention"),
          },
          content: (
            <>
              {lead}
              <Section title={t("approvals.pullRequest")}>
                {pr?.kind === "pr" ? (
                  <>
                    <p>
                      {pr.value.repo} · #{pr.value.number} · {pr.value.branch}
                    </p>
                    <p>
                      {t("approvals.base")}: <Sha value={pr.value.base_sha} />
                    </p>
                    <p>
                      {t("approvals.head")}: <Sha value={pr.value.head_sha} />
                    </p>
                  </>
                ) : (
                  <Empty />
                )}
                {current?.merge && (
                  <p role="status">
                    {t(current.merge.state === "merged" ? "approvals.merged" : "approvals.waitingGithub")}
                  </p>
                )}
                {current?.merge?.sha && <Sha value={current.merge.sha} />}
                {current?.merge?.receipt && (
                  <p>
                    {t("approvals.receipt")}: {label(current.merge.receipt.producer)} ·{" "}
                    {label(current.merge.receipt.kind)}
                  </p>
                )}
              </Section>
              <Section title={t("approvals.mergeStatusTitle")}>
                <p role="status">
                  {review.delivery
                    ? mergeStatusSentence(review.delivery.merge.state, locale)
                    : t(review.delivery === null ? "approvals.mergeUnavailable" : "approvals.mergeLoading")}
                </p>
                {review.delivery?.mergeReasons.map((code) => (
                  <p key={code}>{mergeReasonText(code, locale)}</p>
                ))}
                {review.delivery?.merge.state === "merged" && (
                  <div className="space-y-1">
                    <p>
                      {review.delivery.merge.source === "aegisflow"
                        ? t("approvals.mergedByAegisflow")
                        : t("approvals.mergedOutsideAegisflow")}
                    </p>
                    <p>
                      {t("approvals.mergeSha")}: <Sha value={review.delivery.merge.sha} />
                    </p>
                    {review.delivery.merge.verification === "external_unverified" && (
                      <p role="alert">{t("approvals.mergedContentUnverified")}</p>
                    )}
                  </div>
                )}
                {review.delivery?.carriedApprovals.map((carry, index) => (
                  <p key={`${carry.gate}-${index}`}>
                    {t("approvals.carriedApproval", {
                      gate: t(`approvals.${carry.gate}`),
                      count: carry.changedFiles,
                    })}{" "}
                    {t("approvals.fromBase")}: <Sha value={carry.fromBaseSha} />; {t("approvals.toBase")}:{" "}
                    <Sha value={carry.toBaseSha} />.
                  </p>
                ))}
              </Section>
              <nav
                aria-label={t("approvals.checks")}
                className="flex flex-wrap gap-2 rounded-[14px] border border-border bg-card p-4 text-sm"
              >
                {[
                  {
                    name: t("approvals.suites"),
                    target: "verify",
                    passed: verify?.kind === "verify" && verify.value.passed,
                  },
                  {
                    name: t("approvals.criteria"),
                    target: "criteria",
                    passed:
                      evidence?.kind === "evidence" &&
                      evidence.value.criteria.length > 0 &&
                      evidence.value.criteria.every((c) => c.result === "pass"),
                  },
                  {
                    name: t("approvals.security"),
                    target: "security",
                    passed: security?.kind === "security" && security.value.passed,
                  },
                  {
                    name: t("approvals.review"),
                    target: "review",
                    passed:
                      result?.kind === "review" &&
                      result.value.verdict === "approve" &&
                      result.value.must_fix.length === 0,
                  },
                  {
                    name: t("approvals.mergeProtection"),
                    target: "merge-protection",
                    passed: checks.length > 0 && checks.every((c) => c.passed),
                  },
                ].map((check) => (
                  <span
                    key={check.target}
                    className={`inline-flex items-center gap-1 rounded-md px-2 py-1 text-xs ${check.passed ? "bg-success-surface text-success" : "bg-danger-surface text-danger"}`}
                  >
                    {check.passed ? (
                      <CheckCircle2 size={14} aria-hidden="true" />
                    ) : (
                      <XCircle size={14} aria-hidden="true" />
                    )}
                    <EvidenceLink target={check.target}>
                      {check.name} · {t(check.passed ? "approvals.pass" : "approvals.fail")}
                    </EvidenceLink>
                  </span>
                ))}
              </nav>
              <Section title={t("approvals.review")} id="review">
                {result?.kind === "review" ? (
                  <>
                    <p>
                      {t(result.value.verdict === "approve" ? "approvals.approved" : "approvals.rejected")}
                    </p>
                    <h3 className="font-medium">{t("approvals.mustFix")}</h3>
                    <TextList
                      items={result.value.must_fix.map(
                        (f) => `${f.task_key} · ${f.file} · ${f.problem} · ${f.fix}`,
                      )}
                    />
                    <h3 className="font-medium">{t("approvals.followUps")}</h3>
                    <TextList items={result.value.follow_up.map((f) => `${f.title} · ${f.why}`)} />
                  </>
                ) : (
                  <Empty />
                )}
              </Section>
              <Section title={t("approvals.mergeProtection")} id="merge-protection">
                {checks.length ? (
                  <ul className="space-y-3">
                    {checks.map((c) => (
                      <li key={c.code}>
                        {label(c.code)} · {t(c.passed ? "approvals.pass" : "approvals.fail")}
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
          id: "changes",
          label: t("approvals.tabChanges"),
          content: (
            <>
              {" "}
              <Section title={t("approvals.files")}>
                <TextList items={diff?.files ?? []} />
              </Section>
              <Section title={t("approvals.diff")}>
                {diff ? <DiffViewer text={diff.text} /> : <Empty />}
              </Section>
            </>
          ),
        },
        {
          id: "checks",
          label: t("approvals.tabChecks"),
          anchors: [
            "verify",
            "criteria",
            "browser-qa",
            "security",
            ...(verify?.kind === "verify" ? verify.value.suites.map((suite) => `suite-${suite.id}`) : []),
            ...(security?.kind === "security"
              ? security.value.findings.map((_, i) => `security-finding-${i}`)
              : []),
          ],
          attention: { count: attention, label: t("approvals.itemsAttention") },
          content: (
            <>
              {" "}
              <Section title={t("approvals.suites")} id="verify">
                {verify?.kind === "verify" ? (
                  <>
                    <p>{t(verify.value.passed ? "approvals.pass" : "approvals.fail")}</p>
                    <div
                      role="region"
                      aria-label={t("approvals.suites")}
                      tabIndex={0}
                      className="overflow-auto"
                    >
                      <Table stacked className="w-full text-left text-sm">
                        <thead role="rowgroup">
                          <TableRow className="h-11 border-b border-border">
                            <TableHead
                              scope="col"
                              className="py-2 pr-3 text-xs font-normal text-muted-foreground"
                            >
                              {t("approvals.suites")}
                            </TableHead>
                            <TableHead
                              scope="col"
                              className="p-2 text-right text-xs font-normal text-muted-foreground"
                            >
                              {t("approvals.executed")}
                            </TableHead>
                            <TableHead
                              scope="col"
                              className="p-2 text-right text-xs font-normal text-muted-foreground"
                            >
                              {t("approvals.passed")}
                            </TableHead>
                            <TableHead
                              scope="col"
                              className="p-2 text-right text-xs font-normal text-muted-foreground"
                            >
                              {t("approvals.failed")}
                            </TableHead>
                            <TableHead
                              scope="col"
                              className="p-2 text-right text-xs font-normal text-muted-foreground"
                            >
                              {t("approvals.skipped")}
                            </TableHead>
                          </TableRow>
                        </thead>
                        <tbody role="rowgroup">
                          {verify.value.suites.map((suite) => (
                            <TableRow
                              key={suite.id}
                              id={`suite-${suite.id}`}
                              tabIndex={-1}
                              className="h-11 scroll-mt-8 border-b border-border"
                            >
                              <TableHead scope="row" className="text-left font-normal">
                                {label(suite.id)}
                              </TableHead>
                              {[suite.executed, suite.passed, suite.failed, suite.skipped].map((n, i) => (
                                <TableCell
                                  key={i}
                                  label={t(
                                    (
                                      [
                                        "approvals.executed",
                                        "approvals.passed",
                                        "approvals.failed",
                                        "approvals.skipped",
                                      ] as const
                                    )[i],
                                  )}
                                  className="p-2 text-right"
                                >
                                  {n}
                                </TableCell>
                              ))}
                            </TableRow>
                          ))}
                        </tbody>
                      </Table>
                    </div>
                    <TextList
                      items={verify.value.commands.map(
                        (c) =>
                          `${c.cmd} · ${c.exit_code === null ? t("approvals.noData") : c.exit_code} · ${c.output_tail ?? t("approvals.noData")}`,
                      )}
                    />
                  </>
                ) : (
                  <Empty />
                )}
              </Section>
              <Section title={t("approvals.criteria")} id="criteria">
                {evidence?.kind === "evidence" ? (
                  <div
                    role="region"
                    tabIndex={0}
                    aria-label={t("approvals.criteria")}
                    className="overflow-auto"
                  >
                    <Table stacked className="w-full text-left text-sm">
                      <thead role="rowgroup">
                        <TableRow className="h-11 border-b border-border">
                          <TableHead
                            scope="col"
                            className="py-2 pr-3 text-xs font-normal text-muted-foreground"
                          >
                            {t("approvals.criteria")}
                          </TableHead>
                          <TableHead
                            scope="col"
                            className="py-2 pr-3 text-xs font-normal text-muted-foreground"
                          >
                            {t("approvals.tasks")}
                          </TableHead>
                          <TableHead
                            scope="col"
                            className="py-2 pr-3 text-xs font-normal text-muted-foreground"
                          >
                            {t("approvals.result")}
                          </TableHead>
                          <TableHead
                            scope="col"
                            className="py-2 pr-3 text-xs font-normal text-muted-foreground"
                          >
                            {t("approvals.evidence")}
                          </TableHead>
                        </TableRow>
                      </thead>
                      <tbody role="rowgroup">
                        {evidence.value.criteria.map((c) => (
                          <TableRow key={c.id} className="h-11 border-b border-border">
                            <TableHead scope="row" className="text-left font-normal">
                              {c.id} ·{" "}
                              {acceptance?.kind === "acceptance"
                                ? acceptance.value.criteria.find((row) => row.id === c.id)?.text
                                : t("approvals.noData")}
                            </TableHead>
                            <TableCell label={t("approvals.tasks")} className="pr-3">
                              {c.task_keys.join(", ")}
                            </TableCell>
                            <TableCell label={t("approvals.result")} className="pr-3">
                              {t(`approvals.${c.result}`)}
                            </TableCell>
                            <TableCell label={t("approvals.evidence")}>
                              {c.artifact_ids.map((id) => {
                                const proof = review.snapshot.artifacts.find((a) => a.data.id === id);
                                if (!proof) return <span key={id}>{t("approvals.noData")}</span>;
                                const target =
                                  proof.content.kind === "browser_qa"
                                    ? "browser-qa"
                                    : proof.content.kind === "verify"
                                      ? "verify"
                                      : proof.content.kind === "security"
                                        ? "security"
                                        : proof.content.kind === "review"
                                          ? "review"
                                          : "criteria";
                                return (
                                  <span key={id} className="mr-2">
                                    <EvidenceLink target={target}>{label(proof.content.kind)}</EvidenceLink>
                                  </span>
                                );
                              })}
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
              <Section title={t("approvals.browserQa")} id="browser-qa">
                {qa?.kind === "browser_qa" ? (
                  <>
                    <p>{t(qa.value.passed ? "approvals.pass" : "approvals.fail")}</p>
                    <QaEvidence
                      qa={qa.value}
                      client={client}
                      projectId={projectId}
                      requestId={review.request.data.request_id}
                    />
                  </>
                ) : (
                  <Empty />
                )}
              </Section>
              <Section title={t("approvals.security")} id="security">
                {security?.kind === "security" ? (
                  <>
                    <p>{t(security.value.passed ? "approvals.pass" : "approvals.fail")}</p>
                    <p>{security.value.llm_notes}</p>
                    <ul className="space-y-3">
                      {security.value.findings.map((f, i) => (
                        <li key={i} id={`security-finding-${i}`} tabIndex={-1} className="scroll-mt-8">
                          {f.file}:{f.line} · {f.tool} · {f.rule} · {label(f.severity)} · {label(f.status)}
                        </li>
                      ))}
                    </ul>
                  </>
                ) : (
                  <Empty />
                )}
              </Section>
            </>
          ),
        },
      ]}
    />
  );
}
