"use client";
import type { OutsideLibrary } from "@/generated/contracts";
import { useT } from "@/lib/i18n/provider";

export function OutsideLibraryList({ items }: { items?: readonly OutsideLibrary[] }) {
  const t = useT();
  if (!items?.length) return null;
  return (
    <section className="min-w-0 space-y-3 rounded-xl border border-warning bg-warning-surface p-4 text-sm [overflow-wrap:anywhere]">
      <h2 className="text-base font-semibold">{t("approvals.outsideLibrary")}</h2>
      <p>{t("approvals.outsideWarning")}</p>
      <ul className="space-y-3">
        {items.map((item, index) => (
          <li
            key={`${item.ecosystem}-${item.name}-${index}`}
            className="min-w-0 rounded-lg border border-border bg-card p-3"
          >
            <p className="font-semibold">{item.name}</p>
            <dl className="mt-2 space-y-2">
              <div>
                <dt className="text-muted-foreground">{t("approvals.ecosystem")}</dt>
                <dd>{item.ecosystem}</dd>
              </div>
              <div>
                <dt className="text-muted-foreground">{t("approvals.packagePurpose")}</dt>
                <dd>{item.purpose}</dd>
              </div>
              <div>
                <dt className="text-muted-foreground">{t("approvals.packageReason")}</dt>
                <dd>{item.reason}</dd>
              </div>
            </dl>
          </li>
        ))}
      </ul>
    </section>
  );
}
