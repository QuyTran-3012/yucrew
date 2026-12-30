import type { Locale } from "./i18n/provider";
const missing = (locale: Locale) => (locale === "en" ? "No data" : "Chưa có số liệu");
export function formatTokens(n: number | null, locale: Locale): string {
  if (n === null) return missing(locale);
  const abs = Math.abs(n);
  if (abs < 1000) return new Intl.NumberFormat(locale).format(n);
  let unit = abs >= 1_000_000 ? 1_000_000 : 1000;
  if (unit === 1000 && Math.round(abs / 100) / 10 >= 1000) unit = 1_000_000;
  return `${new Intl.NumberFormat(locale, { maximumFractionDigits: abs / unit < 10 ? 1 : 0 }).format(n / unit)}${unit === 1000 ? "k" : "M"}`;
}
export function formatDuration(n: number | null, locale: Locale) {
  if (n === null) return missing(locale);
  const seconds = Math.round(n / 1000);
  const hours = Math.floor(seconds / 3600);
  const minutes = Math.floor((seconds % 3600) / 60);
  const remainder = seconds % 60;
  const [h, m, sec] = locale === "vi" ? ["giờ", "phút", "giây"] : ["h", "min", "s"];
  return [
    hours ? `${hours} ${h}` : "",
    minutes ? `${minutes} ${m}` : "",
    remainder || (!hours && !minutes) ? `${remainder} ${sec}` : "",
  ]
    .filter(Boolean)
    .join(" ");
}
export function formatUsd(n: number | null, locale: Locale) {
  return n === null
    ? missing(locale)
    : new Intl.NumberFormat(locale, { style: "currency", currency: "USD" }).format(n);
}
export function formatDateTime(value: string | null, locale: Locale, timeZone: string) {
  return value === null || !Number.isFinite(Date.parse(value))
    ? missing(locale)
    : new Intl.DateTimeFormat(locale, { dateStyle: "medium", timeStyle: "short", timeZone }).format(
        new Date(value),
      );
}
export function formatRelativeTime(value: string | null, locale: Locale, now = Date.now()) {
  if (value === null || !Number.isFinite(Date.parse(value))) return missing(locale);
  const seconds = (new Date(value).getTime() - now) / 1000;
  const [divisor, unit] =
    Math.abs(seconds) < 60
      ? ([1, "second"] as const)
      : Math.abs(seconds) < 3600
        ? ([60, "minute"] as const)
        : Math.abs(seconds) < 86400
          ? ([3600, "hour"] as const)
          : ([86400, "day"] as const);
  return new Intl.RelativeTimeFormat(locale, { numeric: "auto" }).format(Math.round(seconds / divisor), unit);
}
export function shortSha(value: string) {
  return value.slice(0, 7);
}
