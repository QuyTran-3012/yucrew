"use client";
import { useEffect, useState } from "react";
import { formatDateTime, formatRelativeTime } from "@/lib/format";
import { useLocale, useT } from "@/lib/i18n/provider";
export function TimeAgo({
  value,
  now,
  compact = false,
}: {
  value: string | null;
  now?: number;
  compact?: boolean;
}) {
  const { locale } = useLocale();
  const t = useT();
  const [clock, setClock] = useState<number | null>(now ?? null);
  const [zone, setZone] = useState("UTC");
  useEffect(() => {
    const update = () => {
      setZone(Intl.DateTimeFormat().resolvedOptions().timeZone);
      setClock(now ?? Date.now());
    };
    const first = setTimeout(update, 0);
    const timer = setInterval(update, 60000);
    return () => {
      clearTimeout(first);
      clearInterval(timer);
    };
  }, [now]);
  if (!value || !Number.isFinite(Date.parse(value))) return <span className="text-xs">{t("noData")}</span>;
  const absolute = formatDateTime(value, locale, zone);
  return (
    <time className="text-xs" dateTime={value} title={absolute}>
      {clock === null
        ? absolute
        : `${formatRelativeTime(value, locale, clock)}${compact ? "" : ` · ${absolute}`}`}
    </time>
  );
}
