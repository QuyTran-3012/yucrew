"use client";
import Link from "next/link";
import type { RepositoryReason, RepositoryResult } from "@/lib/studio-client";
import { useT } from "@/lib/i18n/provider";
import type { MessageKey } from "@/lib/i18n/en";
import { Button } from "@/components/ui/button";
const reasons: Partial<Record<RepositoryReason, MessageKey>> = {
  approval_invalid: "repositories.reason.approval_invalid",
  base_changed: "repositories.reason.base_changed",
  invalid_repository_url: "repositories.reason.invalid_repository_url",
  profile_unavailable: "repositories.reason.profile_unavailable",
  invalid_branch: "repositories.reason.invalid_branch",
  read_required: "repositories.reason.read_required",
  push_required: "repositories.reason.push_required",
  pr_required: "repositories.reason.pr_required",
  active_requests: "repositories.reason.active_requests",
  owner_required: "repositories.reason.owner_required",
  code_map_unavailable: "repositories.reason.code_map_unavailable",
  repository_busy: "repositories.reason.repository_busy",
  clone_required: "repositories.reason.clone_required",
  repository_disabled: "repositories.reason.repository_disabled",
  project_unavailable: "repositories.reason.project_unavailable",
  offline: "repositories.reason.offline",
  locks_unavailable: "repositories.reason.locks_unavailable",
  stream_gap: "repositories.reason.stream_gap",
  stale_snapshot: "repositories.reason.stale_snapshot",
  invalid_idempotency_key: "repositories.reason.invalid_idempotency_key",
  not_applicable: "repositories.reason.not_applicable",
};
export function CommandFeedback({
  result,
  unknown = false,
  onRefresh,
}: {
  result: RepositoryResult | null;
  unknown?: boolean;
  onRefresh?: () => void;
}) {
  const t = useT();
  if (unknown)
    return (
      <p role="status" className="rounded border border-warning p-3 text-warning">
        {t("repositories.unknown")}
      </p>
    );
  if (!result) return null;
  return (
    <div role="status" className="space-y-2 rounded border border-border bg-sunken p-3 text-sm">
      {result.kind === "blocked" ? (
        <>
          <p>{t("repositories.blocked")}</p>
          <ul className="list-inside list-disc">
            {result.reasons.map((reason) => (
              <li key={reason}>
                {Object.hasOwn(reasons, reason) && reasons[reason] ? t(reasons[reason]) : reason}
              </li>
            ))}
          </ul>
          {result.requestKeys && (
            <ul className="list-inside list-disc">
              {result.requestKeys.map((key) => (
                <li key={key}>
                  <Link className="text-link" href={`/requests/${encodeURIComponent(key)}`}>
                    {key}
                  </Link>
                </li>
              ))}
            </ul>
          )}
        </>
      ) : result.kind === "pending" ? (
        <>
          <p>{t("repositories.pending")}</p>
          <Link className="text-link underline" href={result.statusUrl}>
            {t("repositories.follow")}
          </Link>
        </>
      ) : (
        <p>
          {t(
            result.kind === "recorded"
              ? "repositories.recorded"
              : result.kind === "stale"
                ? "repositories.stale"
                : result.kind === "conflict"
                  ? "repositories.conflict"
                  : "repositories.precondition",
          )}
        </p>
      )}
      {onRefresh && ["stale", "conflict", "precondition_required"].includes(result.kind) && (
        <Button variant="outline" onClick={onRefresh}>
          {t("repositories.refresh")}
        </Button>
      )}
    </div>
  );
}
