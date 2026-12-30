"use client";
import type { RepositoryPermissions } from "@/generated/contracts";
import { useLocale, useT } from "@/lib/i18n/provider";
import { formatDateTime } from "@/lib/format";
export function PermissionResult({
  permissions,
  checkedAt = null,
  source = null,
}: {
  permissions: RepositoryPermissions;
  checkedAt?: string | null;
  source?: string | null;
}) {
  const t = useT();
  const { locale } = useLocale();
  const rights = [
    ["repositories.read", permissions.can_read],
    ["repositories.push", permissions.can_push],
    ["repositories.pr", permissions.can_open_pr],
  ] as const;
  return (
    <div className="space-y-3 text-sm">
      <dl className="grid gap-2">
        {rights.map(([label, value]) => (
          <div key={label} className="flex flex-wrap justify-between gap-2">
            <dt className="text-muted-foreground">{t(label)}</dt>
            <dd
              className={
                value === true ? "text-success" : value === false ? "text-danger" : "text-muted-foreground"
              }
            >
              {t(
                value === true
                  ? "repositories.yes"
                  : value === false
                    ? "repositories.no"
                    : "repositories.notChecked",
              )}
            </dd>
          </div>
        ))}
      </dl>
      <dl className="space-y-1 border-t border-border pt-3 text-xs text-muted-foreground">
        <div>
          <dt className="inline">{t("repositories.checkedAt")}: </dt>
          <dd className="inline">
            <time dateTime={checkedAt ?? undefined}>
              {formatDateTime(checkedAt, locale, Intl.DateTimeFormat().resolvedOptions().timeZone)}
            </time>
          </dd>
        </div>
        <div>
          <dt className="inline">{t("repositories.source")}: </dt>
          <dd className="inline">
            {source === "fixture_profile"
              ? t("repositories.fixtureSource")
              : source === "worker"
                ? t("repositories.sourceWorker")
                : source === null
                  ? t("noData")
                  : t("repositories.sourceUnavailable")}
          </dd>
        </div>
      </dl>
      <p className="text-xs text-muted-foreground">{t("repositories.pointInTime")}</p>
    </div>
  );
}
