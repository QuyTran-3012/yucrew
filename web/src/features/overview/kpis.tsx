"use client";
import { Button } from "@/components/ui/button";
import Link from "next/link";
import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from "@/components/ui/tooltip";
import { useLocale, useT } from "@/lib/i18n/provider";
import { LiveDot } from "@/components/live";
import { formatTokens } from "@/lib/format";
import { pendingGates, type StudioSnapshot } from "@/lib/studio-client";
import { requestUsage } from "@/features/runs/usage";
import { averageUsage, firstPass } from "./metrics";
export function Kpis({ snapshot }: { snapshot: StudioSnapshot }) {
  const t = useT();
  const { locale } = useLocale();
  const active = snapshot.requests.filter((r) => r.data.status === "running");
  const gates = pendingGates(snapshot);
  const first = firstPass(snapshot);
  const average = averageUsage(snapshot.requests.map((r) => requestUsage(snapshot, r.data.request_id)));
  const card = "min-w-0 rounded-[14px] border border-border bg-card p-5";
  return (
    <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
      {[
        [t("overview.active"), String(active.length), t("overview.activeCaption")],
        [
          t("overview.first"),
          first.total ? `${Math.round((first.passed / first.total) * 100)}%` : t("overview.noData"),
          first.total ? `${first.passed} ${t("overview.of")} ${first.total}` : t("overview.noData"),
        ],
        [
          t("overview.tokens"),
          `${average.partial ? `${t("overview.partial")} ` : ""}${formatTokens(average.mean, locale)}`,
          t("overview.usageCaption", { reported: average.reported, total: average.total }),
        ],
        [t("overview.waiting"), String(gates.length), t("overview.waitingCaption")],
      ].map(([label, value, caption], index) => (
        <section className={card} key={label}>
          <div className="flex items-center">
            <h2 className="whitespace-nowrap text-sm text-muted-foreground">{label}</h2>
            {index === 1 && (
              <TooltipProvider>
                <Tooltip>
                  <TooltipTrigger asChild>
                    <Button
                      variant="link"
                      type="button"
                      className="ml-2 text-link"
                      aria-label={t("overview.firstCaption")}
                      aria-describedby="first-pass-definition"
                    >
                      ⓘ
                    </Button>
                  </TooltipTrigger>
                  <TooltipContent>{t("overview.firstCaption")}</TooltipContent>
                </Tooltip>
              </TooltipProvider>
            )}
            {index === 1 && (
              <span id="first-pass-definition" className="sr-only">
                {t("overview.firstCaption")}
              </span>
            )}
          </div>
          {label === t("overview.waiting") ? (
            <Link
              className="text-2xl font-semibold tracking-tight text-foreground no-underline"
              href="/approvals"
            >
              {value}
            </Link>
          ) : (
            <p
              className={
                value === t("overview.noData") ? "text-base" : "text-2xl font-semibold tracking-tight"
              }
            >
              {value}
              {index === 0 && active.length > 0 && <LiveDot className="ml-3 align-middle text-success" />}
            </p>
          )}
          <p
            className={`mt-2 whitespace-nowrap text-xs ${["text-success", "text-info", "text-link", "text-warning"][index]}`}
          >
            {caption}
          </p>
        </section>
      ))}
    </div>
  );
}
