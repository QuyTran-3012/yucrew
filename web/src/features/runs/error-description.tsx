"use client";
import type { ErrorKind } from "@/generated/contracts";
import { useT } from "@/lib/i18n/provider";
const actions: Record<
  ErrorKind,
  "temporary" | "fix" | "scopeNext" | "person" | "quotaNext" | "environmentNext"
> = {
  quota: "quotaNext",
  auth: "person",
  timeout: "temporary",
  crash: "temporary",
  test_fail: "fix",
  no_change: "fix",
  budget: "person",
  artifact_invalid: "person",
  sandbox_violation: "person",
  scope_violation: "scopeNext",
  review_changes: "fix",
  design_check_fail: "fix",
  qa_fail: "fix",
  design_drift: "fix",
  preview_unavailable: "temporary",
  environment_missing: "environmentNext",
  security_blocked: "person",
  stale_revision: "person",
  reconciliation_required: "person",
};
export function ErrorDescription({ kind }: { kind: ErrorKind }) {
  const t = useT();
  return (
    <p>
      {t(`runs.error.${kind}`)} · {t(`runs.${actions[kind]}`)}
    </p>
  );
}
