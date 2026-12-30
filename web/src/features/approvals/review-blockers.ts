import type { BlockedReason } from "@/lib/studio-client";
import { artifact, type ReviewData } from "./evidence";
export function reviewBlockers(review: ReviewData): BlockedReason[] {
  const reasons = new Set(review.gate.blockers);
  if (review.gate.gate === "design") {
    const check = artifact(review, "design_check");
    if (check?.kind !== "design_check" || !check.value.passed) reasons.add("design_check_required");
  }
  if (review.gate.gate === "pr") {
    const evidence = artifact(review, "evidence");
    const verify = artifact(review, "verify");
    const security = artifact(review, "security");
    const checked = artifact(review, "review");
    const qa = artifact(review, "browser_qa");
    if (evidence?.kind !== "evidence") reasons.add("evidence_missing");
    else if (
      evidence.value.base_sha !== review.request.baseSha ||
      evidence.value.head_sha !== review.request.headSha ||
      !evidence.value.criteria.length ||
      evidence.value.criteria.some((c) => c.result !== "pass" || !c.artifact_ids.length)
    )
      reasons.add("evidence_stale");
    if (
      verify?.kind !== "verify" ||
      !verify.value.passed ||
      verify.value.scope !== "request" ||
      !verify.value.suites.length ||
      verify.value.suites.some((s) => s.executed < 1 || s.failed > 0) ||
      verify.value.commands.some((c) => c.exit_code !== 0)
    )
      reasons.add("verify_required");
    if (
      security?.kind !== "security" ||
      !security.value.passed ||
      security.value.findings.some(
        (f) => f.status === "open" && (f.severity === "high" || f.severity === "critical"),
      )
    )
      reasons.add("blocking_findings");
    if (checked?.kind !== "review" || checked.value.verdict !== "approve" || checked.value.must_fix.length)
      reasons.add("review_required");
    if (review.request.flags.touches_ui && (qa?.kind !== "browser_qa" || !qa.value.passed))
      reasons.add("browser_qa_required");
    const checks = review.snapshot.prChecks.filter(
      (c) => c.requestId === review.request.data.request_id && c.headSha === review.request.headSha,
    );
    if (!checks.length || checks.some((c) => !c.passed)) reasons.add("merge_protection_required");
  }
  return [...reasons];
}
