"use client";
import { useEffect, useState } from "react";
import { AgentVersionNotice } from "@/components/agent-version-notice";
import { buttonVariants } from "@/components/ui/button";
import Link from "next/link";
import { AsyncState } from "@/components/async-state";
import { PageHeader } from "@/components/page-header";
import { KnowledgeWaiting } from "@/features/knowledge/waiting-card";
import { quotaTime } from "@/features/requests/quota-wait";
import { useLocale, useT } from "@/lib/i18n/provider";
import { pendingGates, type StudioSnapshot } from "@/lib/studio-client";
import { useStudio } from "@/lib/studio-provider";
import { Kpis } from "./kpis";
import { Pipeline } from "./pipeline";
import { Queue } from "./queue";
import { Manager } from "./team";
import { FleetTable } from "@/features/fleet/fleet";
function Dashboard({ snapshot }: { snapshot: StudioSnapshot }) {
  const { locale } = useLocale();
  const waits = snapshot.requests.flatMap((r) => (r.quotaWait ? [r.quotaWait] : []));
  const next = waits.map((w) => w.nextTryAt).sort()[0] ?? null;
  return (
    <div className="space-y-6">
      {waits.length > 0 && (
        <p className="rounded-xl border border-border bg-card p-4">
          {locale === "vi" ? "Chờ quota" : "Waiting for quota"}: {waits.length},{" "}
          {locale === "vi" ? "thử lại" : "next try"} {quotaTime(next, locale)}
        </p>
      )}
      <Kpis snapshot={snapshot} />
      <div className="grid min-w-0 gap-6 xl:grid-cols-[minmax(560px,1.65fr)_minmax(320px,1fr)]">
        <div className="min-w-0 space-y-5">
          <Pipeline snapshot={snapshot} />
          <Manager snapshot={snapshot} />
        </div>
        <div className="min-w-0 space-y-6">
          <Queue snapshot={snapshot} />
          <KnowledgeWaiting waiting={snapshot.knowledgeWaiting} />
        </div>
      </div>
      <FleetTable compact projectId={snapshot.projectId} />
    </div>
  );
}
export function Overview() {
  const { client, snapshot, status, refresh, lastSyncedAt } = useStudio();
  const [agentState, setAgentState] = useState<string | null>(null);
  useEffect(() => {
    if (!client) return;
    let live = true;
    void client.portfolio(new Date(Date.now() - 86400000).toISOString()).then(
      (data) => {
        if (live) setAgentState(data.agentVersionState);
      },
      () => {
        if (live) setAgentState(null);
      },
    );
    return () => {
      live = false;
    };
  }, [client]);
  const t = useT();
  const active = snapshot?.requests.filter((r) => r.data.status === "running").length ?? 0;
  const gates = snapshot ? pendingGates(snapshot).length : 0;
  return (
    <div className="space-y-6">
      <PageHeader
        title={t("overview.title")}
        description={snapshot?.requests.length ? t("overview.summary", { runs: active, gates }) : undefined}
        actions={
          <Link className={buttonVariants({})} href="/requests?new=1">
            {t("overview.newRequest")}
          </Link>
        }
      />
      <AgentVersionNotice state={agentState} />
      <AsyncState
        status={status === "empty" ? "ready" : status}
        onRetry={refresh}
        lastSyncedAt={lastSyncedAt}
      >
        {snapshot?.requests.length ? <Dashboard snapshot={snapshot} /> : <p>{t("overview.empty")}</p>}
      </AsyncState>
    </div>
  );
}
