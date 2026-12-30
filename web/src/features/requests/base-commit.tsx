"use client";
import type { RequestView } from "@/lib/studio-client";
import { Sha } from "@/components/sha";
import { TimeAgo } from "@/components/time-ago";
import { useT } from "@/lib/i18n/provider";

export function BaseCommit({
  request,
  sha = request.baseSha,
}: {
  request: RequestView;
  sha?: string | null;
}) {
  const t = useT();
  if (!sha) return null;
  const current = sha === request.baseSha;
  return (
    <section aria-label={t("requests.baseCommit")} className="space-y-1 text-sm text-muted-foreground">
      <p>
        {t("requests.baseCommit")} <Sha value={sha} />, {t("requests.baseFetched")}{" "}
        <TimeAgo value={current ? (request.baseFetchedAt ?? null) : null} compact />
      </p>
      {current && request.baseRefreshError && <p>{t("requests.baseRefreshFailed")}</p>}
    </section>
  );
}
