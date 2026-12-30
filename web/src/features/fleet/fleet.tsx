"use client";
import { Table, TableRow, TableHead, TableCell } from "@/components/ui/table";
import { Button, buttonVariants } from "@/components/ui/button";

import { Select, SelectField } from "@/components/ui/select";
import Link from "next/link";
import { AskButton } from "@/features/ask-manager/ask-button";
import { useEffect, useRef, useState } from "react";
import { PageHeader } from "@/components/page-header";
import { LiveDot } from "@/components/live";
import { Badge } from "@/components/ui/badge";
import { useStudio } from "@/lib/studio-provider";
import { useLocale } from "@/lib/i18n/provider";
import { formatTokens } from "@/lib/format";
import { registry as workflowRegistry } from "@/lib/registry";
import type { Fleet, AgentRegistry } from "@/lib/agent-management";
import { messages } from "./messages";

type Locale = "en" | "vi";
type Row = Fleet["rows"][number];
type Window = Row["current"];
export function formatRate(current: Window, previous: Window, locale: Locale): string {
  const m = messages[locale];
  if (current.rate === null)
    return current.valid
      ? locale === "vi"
        ? `${current.passed} trên ${current.valid} đạt`
        : `${current.passed} of ${current.valid} passed`
      : m.noData;
  const pct = Math.round(current.rate * 100);
  if (previous.rate === null) return `${pct}%`;
  const was = Math.round(previous.rate * 100);
  const arrow = current.rate > previous.rate ? " ↑" : current.rate < previous.rate ? " ↓" : "";
  return `${pct}%${arrow} ${locale === "vi" ? "trước đó" : "was"} ${was}%`;
}
export function formatCost(cost: Row["cost24h"], locale: Locale): string {
  if (cost === null) return messages[locale].noData;
  const entries = Object.entries(cost);
  if (!entries.length) return "$0.00";
  return entries
    .map(([currency, rawAmount]) => {
      const amount = Number(rawAmount);
      if (!Number.isFinite(amount)) return `${rawAmount} ${currency}`;
      const value = amount > 0 && amount < 0.01 ? `<$0.01` : amount.toFixed(2);
      return currency === "USD" ? (value.startsWith("<") ? value : `$${value}`) : `${value} ${currency}`;
    })
    .join(", ");
}
function formatCli(cli: string): string {
  if (cli.toLowerCase().startsWith("claude")) return "Claude";
  if (cli.toLowerCase().startsWith("codex")) return "Codex";
  return cli;
}
function formatTier(tier: string, locale: Locale): string {
  const m = messages[locale];
  return tier === "cheap" ? m.lowCost : tier === "strong" ? m.strong : tier === "risk" ? m.byTaskRisk : tier;
}
function roleDescription(role: string, locale: Locale): string | null {
  const m = messages[locale];
  return role === "manager"
    ? m.managerDescription
    : role === "verification"
      ? m.verificationDescription
      : role === "worker"
        ? m.workerDescription
        : null;
}
function statusBadge(row: Row, locale: Locale) {
  const m = messages[locale];
  const text = row.role === "manager" ? m.watching : row.state === "running" ? m.running : m.idle;
  const tone =
    row.role === "manager"
      ? "bg-success-surface text-success"
      : row.state === "running"
        ? "bg-info-surface text-info"
        : "bg-muted text-muted-foreground";
  return (
    <Badge className={`${tone} items-center gap-1.5`}>
      {row.role !== "manager" && row.state === "running" && <LiveDot />}
      {text}
    </Badge>
  );
}
function rateDisplay(current: Window, previous: Window, locale: Locale) {
  if (current.rate === null) return null;
  const pct = Math.round(current.rate * 100);
  if (previous.rate === null) return { pct: `${pct}%`, change: null };
  const was = Math.round(previous.rate * 100);
  const arrow = current.rate > previous.rate ? "↑ " : current.rate < previous.rate ? "↓ " : "";
  return { pct: `${pct}%`, change: `${arrow}${locale === "vi" ? "trước đó" : "was"} ${was}%` };
}
export function fleetValues(row: Row, locale: Locale) {
  const m = messages[locale];
  return {
    role:
      (
        {
          manager: "Manager",
          planner: "Planner",
          developer: "Developer",
          designer: "UI designer",
          tester: "Tester",
          verification: locale === "vi" ? "Kiểm chứng" : "Verification",
          reviewer: "Reviewer",
          analyst: "Analyst",
          worker: "Worker",
        } as Record<string, string>
      )[row.role] ?? row.role,
    status: row.role === "manager" ? m.watching : row.state === "running" ? m.running : m.idle,
    runs: row.role === "manager" ? m.noStages : String(row.current.valid),
    rate: formatRate(row.current, row.previous, locale),
    tokens: row.tokens24h === null ? m.noData : formatTokens(row.tokens24h, locale),
  };
}
export function FleetTable({ projectId, compact = false }: { projectId?: string; compact?: boolean }) {
  const { client } = useStudio();
  const { locale } = useLocale();
  const m = messages[locale];
  const [data, setData] = useState<Fleet | null>(null);
  const [registry, setRegistry] = useState<AgentRegistry | null>(null);
  const [state, setState] = useState<"loading" | "ready" | "error">("loading");
  const [retry, setRetry] = useState(0);
  const generation = useRef(0);
  useEffect(() => {
    if (!client) return;
    const current = generation;
    const token = ++current.current;
    const timer = setTimeout(() => {
      setState("loading");
      void client.fleet(projectId).then(
        (value) => {
          if (current.current === token) {
            setData(value);
            setState("ready");
          }
        },
        () => {
          if (current.current === token) setState("error");
        },
      );
      if (!compact)
        void client.agentRegistry().then(
          (value) => {
            if (current.current === token) setRegistry(value.value);
          },
          () => {
            if (current.current === token) setRegistry(null);
          },
        );
    }, 0);
    return () => {
      clearTimeout(timer);
      if (current.current === token) current.current++;
    };
  }, [client, projectId, retry, compact]);
  const rows = data?.rows ?? [];
  const simulated =
    rows.some((r) => r.sources.length > 0) && rows.every((r) => r.sources.every((s) => s === "simulated"));
  return (
    <section className={`min-w-0 space-y-3 ${compact ? "rounded-xl border border-border bg-card p-4" : ""}`}>
      {compact && (
        <div className="flex justify-between gap-3">
          <h2 className="text-base font-semibold">{m.title}</h2>
          <Link className="text-sm text-link underline-offset-4 hover:underline" href="/fleet">
            {m.openFleet}
          </Link>
        </div>
      )}
      {state === "loading" && <p role="status">{m.loading}</p>}
      {state === "error" && (
        <p role="alert">
          {m.error} {data && m.stale}{" "}
          <Button variant="link" className="underline" onClick={() => setRetry((n) => n + 1)}>
            {m.retry}
          </Button>
        </p>
      )}
      {data && (
        <>
          {!compact && simulated && (
            <p className="rounded-lg border border-border bg-card p-4">{m.simulated}</p>
          )}
          {!compact && rows.some((r) => r.missingUsage24h > 0) && (
            <p className="rounded-lg border border-border bg-card p-4">{m.missing}</p>
          )}
          <div
            role="region"
            tabIndex={0}
            aria-label={m.title}
            className={
              compact ? "overflow-x-auto" : "overflow-x-auto rounded-xl border border-border bg-card"
            }
          >
            <Table stacked className="w-full text-left text-sm">
              <thead role="rowgroup">
                <TableRow className="h-auto border-b-0">
                  {(compact
                    ? [m.role, m.status, m.runs, m.rate, m.tokens]
                    : [m.role, m.runsOn, m.status, m.runs, m.rate, m.tokens, m.cost, m.action]
                  ).map((h) => (
                    <TableHead
                      scope="col"
                      className={`border-b border-border p-3 text-xs text-muted-foreground ${[m.runs, m.rate, m.tokens, m.cost].some((numeric) => numeric === h) ? "text-right" : "text-left"}`}
                      key={h}
                    >
                      {h}
                    </TableHead>
                  ))}
                </TableRow>
              </thead>
              <tbody role="rowgroup">
                {rows.map((row) => {
                  const v = fleetValues(row, locale);
                  const stage = registry?.stages.find((s) => s.role === row.role && s.settings !== null);
                  const stageId = Object.entries(workflowRegistry.stages).find(
                    ([, s]) => s.role === row.role && s.kind === "llm",
                  )?.[0];
                  const linkStage = stage?.id ?? stageId;
                  const rate = rateDisplay(row.current, row.previous, locale);
                  return (
                    <TableRow key={row.role} className="h-auto border-b border-border last:border-0">
                      <TableCell className="p-3 align-top font-semibold">
                        {v.role}
                        {roleDescription(row.role, locale) && (
                          <small className="mt-1 block font-normal text-muted-foreground">
                            {roleDescription(row.role, locale)}
                          </small>
                        )}
                      </TableCell>
                      {!compact && (
                        <TableCell label={m.runsOn} className="p-3">
                          {row.role === "manager" ? (
                            <>
                              {m.rules}
                              <br />
                              <small>{m.noModel}</small>
                            </>
                          ) : stage ? (
                            <>
                              {stage.settings?.cliOrder[0] ? formatCli(stage.settings.cliOrder[0]) : "–"}
                              <br />
                              <small>
                                {stage.settings?.modelTier
                                  ? formatTier(stage.settings.modelTier, locale)
                                  : "–"}
                              </small>
                            </>
                          ) : registry && (row.role === "worker" || row.role === "verification") ? (
                            <>
                              {m.code}
                              <br />
                              <small>{m.noModel}</small>
                            </>
                          ) : (
                            "–"
                          )}
                        </TableCell>
                      )}
                      <TableCell label={m.status} className="p-3">
                        {statusBadge(row, locale)}
                      </TableCell>
                      <TableCell label={m.runs} className="p-3 text-right tabular-nums">
                        {v.runs}
                      </TableCell>
                      <TableCell label={m.rate} className="p-3 text-right tabular-nums">
                        {rate ? (
                          <>
                            <strong className="block">{rate.pct}</strong>
                            {rate.change && (
                              <small className="block text-muted-foreground">{rate.change}</small>
                            )}
                          </>
                        ) : (
                          v.rate
                        )}
                      </TableCell>
                      <TableCell label={m.tokens} className="p-3 text-right tabular-nums">
                        {v.tokens}
                      </TableCell>
                      {!compact && (
                        <>
                          <TableCell label={m.cost} className="p-3 text-right tabular-nums">
                            {formatCost(row.cost24h, locale)}
                          </TableCell>
                          <TableCell label={m.action} className="p-3">
                            <div className="flex flex-wrap items-center gap-2">
                              {row.role === "manager" ? (
                                <Link
                                  className={buttonVariants({ variant: "outline", size: "sm" })}
                                  href="/manager"
                                >
                                  {m.openManager}
                                </Link>
                              ) : (
                                linkStage && (
                                  <Link
                                    className={buttonVariants({ variant: "outline", size: "sm" })}
                                    href={`/workspace/agents?stage=${encodeURIComponent(linkStage)}`}
                                  >
                                    {m.settings}
                                  </Link>
                                )
                              )}
                              <AskButton
                                locale={locale}
                                action="role"
                                name={v.role}
                                projectId={projectId}
                                disabled={row.current.valid === 0}
                              />
                            </div>
                          </TableCell>
                        </>
                      )}
                    </TableRow>
                  );
                })}
              </tbody>
            </Table>
          </div>
          {!compact && <p className="text-sm text-muted-foreground">{m.footnote}</p>}
        </>
      )}
    </section>
  );
}
export function FleetPage() {
  const { projects } = useStudio();
  const { locale } = useLocale();
  const m = messages[locale];
  const [project, setProject] = useState<string | undefined>(undefined);
  const [initialized, setInitialized] = useState(false);
  useEffect(() => {
    const update = () => {
      setProject(new URLSearchParams(window.location.search).get("project") || undefined);
      setInitialized(true);
    };
    update();
    window.addEventListener("popstate", update);
    return () => window.removeEventListener("popstate", update);
  }, []);
  return (
    <div className="space-y-6">
      <PageHeader title={m.title} description={m.description} />
      <div className="flex justify-end">
        <SelectField label={m.project} layout="inline">
          <Select
            aria-label={m.project}

            value={project ?? ""}
            onChange={(e) => {
              const value = e.target.value;
              const url = new URL(window.location.href);
              if (value) url.searchParams.set("project", value);
              else url.searchParams.delete("project");
              window.history.pushState(null, "", url);
              setProject(value || undefined);
            }}
          >
            <option value="">{m.all}</option>
            {projects.map((p) => (
              <option key={p.projectId} value={p.projectId}>
                {p.name}
              </option>
            ))}
          </Select>
        </SelectField>
      </div>
      {initialized && <FleetTable projectId={project} />}
    </div>
  );
}
