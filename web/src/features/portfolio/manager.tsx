"use client";
import { Table, TableRow, TableHead, TableCell } from "@/components/ui/table";
import { Button } from "@/components/ui/button";

import { Select, SelectField } from "@/components/ui/select";
import Link from "next/link";
import { AskButton } from "@/features/ask-manager/ask-button";
import { useEffect, useRef, useState } from "react";
import { quotaTime } from "@/features/requests/quota-wait";
import { PageHeader } from "@/components/page-header";
import { managerText } from "@/features/runs/manager-messages";
import { useStudio } from "@/lib/studio-provider";
import { useLocale, useT } from "@/lib/i18n/provider";
import { en as reasonsEn, vi as reasonsVi } from "@/features/requests/messages";
import type { Portfolio } from "@/lib/studio-client";
import { en as statusEn, type MessageKey } from "@/lib/i18n/en";
import { messages } from "./messages";
import { SystemStatus, HealthDetails } from "./system-status";
import type { SystemHealth } from "@/lib/agent-management";
type Period = "24h" | "7d" | "30d";
function selected(): Period {
  const p = new URLSearchParams(window.location.search).get("period");
  return p === "7d" || p === "30d" ? p : "24h";
}
export function Manager() {
  const { client } = useStudio();
  const { locale } = useLocale();
  const t = useT();
  const statusName = (code: string) => (Object.hasOwn(statusEn, code) ? t(code as MessageKey) : code);
  const m = messages[locale];
  const [period, setPeriod] = useState<Period>("24h");
  const [initialized, setInitialized] = useState(false);
  const [data, setData] = useState<Portfolio | null>(null);
  const [state, setState] = useState<"loading" | "ready" | "error">("loading");
  const [retry, setRetry] = useState(0);
  const [health, setHealth] = useState<SystemHealth | null>(null);
  const [healthState, setHealthState] = useState<"loading" | "ready" | "error">("loading");
  const [healthRetry, setHealthRetry] = useState(0);
  useEffect(() => {
    if (!client) return;
    let active = true;
    const timer = setTimeout(() => {
      setHealthState("loading");
      void client
        .systemHealth()
        .then((value) => {
          if (active) {
            setHealth(value);
            setHealthState("ready");
          }
        })
        .catch(() => {
          if (active) setHealthState("error");
        });
    }, 0);
    return () => {
      active = false;
      clearTimeout(timer);
    };
  }, [client, healthRetry]);
  const generation = useRef(0);
  useEffect(() => {
    const update = () => {
      setPeriod(selected());
      setInitialized(true);
    };
    update();
    window.addEventListener("popstate", update);
    return () => window.removeEventListener("popstate", update);
  }, []);
  useEffect(() => {
    if (!initialized || !client) return;
    const current = generation;
    const token = ++current.current;
    const timer = setTimeout(() => {
      setState("loading");
      const days = period === "24h" ? 1 : period === "7d" ? 7 : 30;
      void client
        .portfolio(new Date(Date.now() - days * 86400000).toISOString())
        .then((value) => {
          if (current.current === token) {
            setData(value);
            setState("ready");
          }
        })
        .catch(() => {
          if (current.current === token) setState("error");
        });
    }, 0);
    return () => {
      clearTimeout(timer);
      if (current.current === token) current.current++;
    };
  }, [client, period, retry, initialized]);
  const link = (project: string, path: string) =>
    `${path}${path.includes("?") ? "&" : "?"}project=${encodeURIComponent(project)}`;
  const reason = (code: string) => {
    const table = locale === "vi" ? reasonsVi : reasonsEn;
    const key = `requests.reason.${code}` as keyof typeof reasonsEn;
    return Object.hasOwn(table, key) ? table[key] : managerText(code, locale);
  };
  return (
    <div className="min-w-0 space-y-6">
      <PageHeader title={m.title} actions={<AskButton locale={locale} action="today" />} />
      <Button variant="outline" size="sm" onClick={() => setRetry((n) => n + 1)}>
        {m.refresh}
      </Button>
      {state === "loading" && <p role="status">{m.loading}</p>}
      {state === "error" && (
        <p role="alert">
          {m.error} {data && m.stale}
        </p>
      )}
      {data && (
        <>
          <section className="space-y-3 rounded-lg border border-border bg-card p-4">
            <h2 className="text-lg font-semibold">{m.waiting}</h2>
            {data.waitingForOwner.items.length === 0 ? (
              <p>{m.empty}</p>
            ) : (
              <div role="region" tabIndex={0} aria-label={m.waiting} className="overflow-x-auto">
                <Table stacked aria-label={m.waiting} className="w-full text-left text-sm">
                  <thead role="rowgroup">
                    <TableRow className="h-auto border-b-0">
                      {[m.project, m.request, m.reason, m.since].map((x) => (
                        <TableHead className="p-3" key={x}>
                          {x}
                        </TableHead>
                      ))}
                    </TableRow>
                  </thead>
                  <tbody role="rowgroup">
                    {data.waitingForOwner.items.map((item) => {
                      const path = item.gateRunId
                        ? `/approvals/${encodeURIComponent(item.gateRunId)}`
                        : `/requests/${encodeURIComponent(item.key)}`;
                      return (
                        <TableRow
                          className="h-auto border-b-0 border-t border-border"
                          key={`${item.project.id}:${item.requestId}:${item.gateRunId ?? item.kind}`}
                        >
                          <TableCell className="p-3">{item.project.name}</TableCell>
                          <TableCell label={m.request} className="p-3">
                            <Link className="underline" href={link(item.project.id, path)}>
                              {item.key} · {item.title}
                            </Link>
                          </TableCell>
                          <TableCell label={m.reason} className="p-3">
                            {m.kinds[item.kind as keyof typeof m.kinds] ?? item.kind}
                            {item.reason && `: ${reason(item.reason)}`}
                          </TableCell>
                          <TableCell label={m.since} className="p-3">
                            {item.since ? new Date(item.since).toLocaleString(locale) : m.notRecorded}
                          </TableCell>
                        </TableRow>
                      );
                    })}
                  </tbody>
                </Table>
              </div>
            )}
            {data.waitingForOwner.total > data.waitingForOwner.items.length && (
              <p>{m.hidden(data.waitingForOwner.total - data.waitingForOwner.items.length)}</p>
            )}
          </section>
        </>
      )}
      <SystemStatus
        data={health}
        locale={locale}
        state={healthState}
        retry={() => setHealthRetry((n) => n + 1)}
      />
      {data && (
        <>
          <section className="space-y-3 rounded-lg border border-border bg-card p-4">
            <h2 className="text-lg font-semibold">{m.projects}</h2>
            {data.projects.length === 0 ? (
              <p>{m.empty}</p>
            ) : (
              <div role="region" tabIndex={0} aria-label={m.projects} className="overflow-x-auto">
                <Table stacked aria-label={m.projects} className="w-full text-left text-sm">
                  <thead role="rowgroup">
                    <TableRow className="h-auto border-b-0">
                      {[m.project, m.status, m.runs, m.dependencies, m.tokens].map((x) => (
                        <TableHead className="p-3" key={x}>
                          {x}
                        </TableHead>
                      ))}
                    </TableRow>
                  </thead>
                  <tbody role="rowgroup">
                    {data.projects.map((p) => (
                      <TableRow className="h-auto border-b-0 border-t border-border" key={p.id}>
                        <TableCell className="p-3">
                          {p.name}
                          {p.waitingQuota > 0 && (
                            <p>
                              {locale === "vi" ? "Chờ quota" : "Waiting for quota"}: {p.waitingQuota},{" "}
                              {locale === "vi" ? "thử lại" : "next try"} {quotaTime(p.nextQuotaTryAt, locale)}
                            </p>
                          )}
                        </TableCell>
                        <TableCell label={m.status} className="p-3">
                          {Object.entries(p.openRequests)
                            .filter(([, n]) => n > 0)
                            .map(([s, n]) => `${statusName(s)}: ${n}`)
                            .join(", ") || "–"}
                        </TableCell>
                        <TableCell label={m.runs} className="p-3">
                          {p.runs.queued} / {p.runs.running}
                        </TableCell>
                        <TableCell label={m.dependencies} className="p-3">
                          {p.waitingDependencies}
                        </TableCell>
                        <TableCell label={m.tokens} className="p-3">
                          {p.tokensToday?.toLocaleString(locale) ?? m.notRecorded} /{" "}
                          {p.dailyLimit?.toLocaleString(locale) ?? m.noLimit}
                        </TableCell>
                      </TableRow>
                    ))}
                  </tbody>
                </Table>
              </div>
            )}
          </section>
          <section className="space-y-3 rounded-lg border border-border bg-card p-4">
            <h2 className="text-lg font-semibold">{m.digest}</h2>
            <SelectField label={m.period} layout="inline">
              <Select
                aria-label={m.period}

                value={period}
                onChange={(e) => {
                  const value = e.target.value as Period;
                  const url = new URL(window.location.href);
                  url.searchParams.set("period", value);
                  window.history.pushState(null, "", url);
                  setPeriod(value);
                }}
              >
                <option value="24h">{locale === "vi" ? "24 giờ" : "24 hours"}</option>
                <option value="7d">{locale === "vi" ? "7 ngày" : "7 days"}</option>
                <option value="30d">{locale === "vi" ? "30 ngày" : "30 days"}</option>
              </Select>
            </SelectField>
            {data.digest.entries.map((entry, i) => (
              <p key={`${entry.code}:${i}`}>
                {entry.count?.toLocaleString(locale) ?? m.notRecorded}{" "}
                {m.digestCodes[entry.code as keyof typeof m.digestCodes] ?? entry.code}:{" "}
                {entry.sources.map((source, j) => (
                  <span key={`${source.project.id}:${source.key}:${j}`}>
                    {j > 0 && ", "}
                    <Link
                      className="underline"
                      href={link(source.project.id, `/requests/${encodeURIComponent(source.key)}`)}
                    >
                      {source.project.name} · {source.key}
                    </Link>
                  </span>
                ))}
                {(entry.code === "requests_created" || entry.code === "requests_merged") &&
                  entry.count !== null &&
                  entry.count > entry.sources.length &&
                  ` ${m.more(entry.count - entry.sources.length)}`}
              </p>
            ))}
            <p>{m.excluded}</p>
          </section>
        </>
      )}
      <HealthDetails data={health} locale={locale} />
    </div>
  );
}
