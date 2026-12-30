import { useT } from "@/lib/i18n/provider";
import { shortSha } from "@/lib/format";
import { CopyButton } from "./copy-button";
export function Sha({ value }: { value: string | null }) {
  const t = useT();
  if (value === null) return <span aria-label={t("noData")}>—</span>;
  return (
    <span className="inline-flex items-center gap-1">
      <code>{shortSha(value)}</code>
      <CopyButton value={value} />
    </span>
  );
}
