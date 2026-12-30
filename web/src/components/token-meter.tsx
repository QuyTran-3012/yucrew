"use client";
import { formatTokens } from "@/lib/format";
import { useLocale, useT } from "@/lib/i18n/provider";
export function TokenMeter({
  used,
  limit,
  held,
  awaiting,
  scope,
}: {
  used: number | null;
  limit: number | null;
  held: number | null;
  awaiting: number | null;
  scope: string;
}) {
  const { locale } = useLocale();
  const t = useT();
  if (used === null || limit === null) return <p className="text-xs">{t("noData")}</p>;
  const sentence = `${formatTokens(used, locale)} / ${formatTokens(limit, locale)} · ${scope}`;
  const widths = [used, held ?? 0, awaiting ?? 0].map((n) =>
    limit > 0 ? Math.max(0, (n / limit) * 100) : 0,
  );
  return (
    <div className="space-y-2 text-xs">
      <p>{sentence}</p>
      <div
        role="meter"
        aria-label={t("used")}
        aria-valuemin={0}
        aria-valuemax={Math.max(0, limit)}
        aria-valuenow={Math.min(Math.max(0, used), Math.max(0, limit))}
        aria-valuetext={`${sentence}${used > limit ? ` · ${t("overLimit")}` : ""}`}
        className="flex h-2 overflow-hidden rounded bg-muted"
      >
        <div className="h-full shrink-0 bg-brand" style={{ width: `${widths[0]}%` }} />
        <div className="h-full shrink-0 bg-info" style={{ width: `${widths[1]}%` }} />
        <div className="meter-stripes h-full shrink-0 bg-warning" style={{ width: `${widths[2]}%` }} />
      </div>
      <p>
        {t("held")}: {formatTokens(held, locale)} · {t("awaiting")}: {formatTokens(awaiting, locale)}
      </p>
      {used > limit && <p>{t("overLimit")}</p>}
    </div>
  );
}
