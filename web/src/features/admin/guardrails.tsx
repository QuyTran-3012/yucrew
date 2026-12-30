"use client";
import { Table, TableRow, TableHead, TableCell } from "@/components/ui/table";
import { Button } from "@/components/ui/button";
import Link from "next/link";
import { useEffect, useState } from "react";
import { PageHeader } from "@/components/page-header";
import { useStudio } from "@/lib/studio-provider";
import { useLocale } from "@/lib/i18n/provider";
import type { GuardrailsView } from "@/lib/studio-client";
import { messages } from "./messages";
import { codeLabel } from "@/lib/code-labels";

export function Guardrails() {
  const { client, projectId } = useStudio();
  const { locale } = useLocale();
  const m = messages[locale];
  const [result, setResult] = useState<{ projectId: string; data: GuardrailsView } | null>(null);
  const [failure, setFailure] = useState<{ projectId: string; retry: number } | null>(null);
  const [retry, setRetry] = useState(0);
  useEffect(() => {
    let live = true;
    if (client && projectId)
      void client
        .guardrails(projectId)
        .then((data) => {
          if (live) setResult({ projectId, data });
        })
        .catch(() => {
          if (live) setFailure({ projectId, retry });
        });
    return () => {
      live = false;
    };
  }, [client, projectId, retry]);
  const data = result?.projectId === projectId ? result.data : null;
  const failed = failure?.projectId === projectId && failure.retry === retry;
  const number = (n: number | null | undefined) =>
    n == null ? m.notRecorded : new Intl.NumberFormat(locale).format(n);
  const table = (title: string, rows: [string, number | null | undefined][]) => (
    <section>
      <h2 className="font-semibold">{title}</h2>
      <Table stacked aria-label={title} className="w-full text-left text-sm">
        <thead role="rowgroup" className="sr-only">
          <TableRow className="h-auto border-b-0">
            <TableHead>{title}</TableHead>
            <TableHead>{locale === "vi" ? "Giá trị" : "Value"}</TableHead>
          </TableRow>
        </thead>
        <tbody role="rowgroup">
          {rows.length ? (
            rows.map(([name, value]) => (
              <TableRow className="h-auto border-b-0 border-t border-border" key={name}>
                <TableHead scope="row" className="p-2 text-left font-normal">
                  {codeLabel(name, locale)}{" "}
                  {codeLabel(name, locale) !== name && (
                    <small className="text-muted-foreground">{name}</small>
                  )}
                </TableHead>
                <TableCell label={locale === "vi" ? "Giá trị" : "Value"} className="p-2">
                  {number(value)}
                </TableCell>
              </TableRow>
            ))
          ) : (
            <TableRow className="h-auto border-b-0">
              <TableCell className="p-2">{m.empty}</TableCell>
            </TableRow>
          )}
        </tbody>
      </Table>
    </section>
  );
  return (
    <div className="min-w-0 space-y-6">
      <PageHeader title={m.guardrails} />
      <p>
        {m.configuration}{" "}
        <Link className="underline" href="/cost">
          {m.daily}
        </Link>
      </p>
      {failed ? (
        <div role="alert">
          {m.error}{" "}
          <Button variant="link" className="underline" onClick={() => setRetry((n) => n + 1)}>
            {m.retry}
          </Button>
        </div>
      ) : !data ? (
        <p role="status">{m.loading}</p>
      ) : (
        <div className="space-y-5">
          <p>
            {m.period}: <time dateTime={data.fromAt}>{new Date(data.fromAt).toLocaleString(locale)}</time> –{" "}
            <time dateTime={data.toAt}>{new Date(data.toAt).toLocaleString(locale)}</time>
          </p>
          <h2 className="font-semibold">{m.limits}</h2>
          {table(m.workflows, Object.entries(data.extraPerRequest))}
          {table(
            m.causes,
            Object.entries(data.extraPerCause).map(([name, limit]) => [
              `${codeLabel(name, locale)} (${codeLabel(limit.scope, locale)}) · ${name}`,
              limit.count,
            ]),
          )}
          {table(m.slots, [[m.slots, data.sandboxSlots]])}
          {table(m.granted, [
            [m.granted, data.extraGranted],
            [m.refused, data.extraRefused],
          ])}
          {table(m.decisions, [
            ...Object.entries(data.decisions),
            [m.missingRule, data.decisionsMissingRule],
          ])}
          {table(m.attempts, Object.entries(data.attempts))}
          {table(m.gates, Object.entries(data.gates))}
          {table(m.blocked, [...Object.entries(data.blocked), [m.missingReason, data.blockedMissingReason]])}
        </div>
      )}
    </div>
  );
}
