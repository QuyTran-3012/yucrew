"use client";
import { Table, TableRow, TableHead, TableCell } from "@/components/ui/table";
import { Button } from "@/components/ui/button";

import { Select, SelectField } from "@/components/ui/select";
import Link from "next/link";
import { useEffect, useRef, useState } from "react";
import { PageHeader } from "@/components/page-header";
import { useStudio } from "@/lib/studio-provider";
import { useLocale } from "@/lib/i18n/provider";
import { isApiError } from "@/lib/api/errors";
import type { AuditPage } from "@/lib/studio-client";
import { messages } from "./messages";
import { codeLabel } from "@/lib/code-labels";

function selection() {
  const q = new URLSearchParams(window.location.search);
  return {
    scope: q.get("scope") === "all" ? "all" : "project",
    source: q.get("source") ?? "",
    requestId: q.get("requestId") ?? "",
  };
}
/** Chi tiết có thể lồng một tầng (trước, sau); hiện thành từng cặp mã và giá trị. */
function pairs(detail: Record<string, unknown>, prefix = ""): [string, string][] {
  return Object.entries(detail).flatMap(([name, value]): [string, string][] =>
    value !== null && typeof value === "object"
      ? pairs(value as Record<string, unknown>, `${prefix}${name}.`)
      : [[prefix + name, value === null ? "–" : String(value)]],
  );
}
export function Audit() {
  const { client, projectId, snapshot } = useStudio();
  const { locale } = useLocale();
  const m = messages[locale];
  const [filters, setFilters] = useState({ scope: "project", source: "", requestId: "" });
  const [storedPage, setPage] = useState<AuditPage | null>(null);
  const [pageKey, setPageKey] = useState("");
  const key = JSON.stringify([projectId, filters]);
  const page = pageKey === key ? storedPage : null;
  const [state, setState] = useState<"loading" | "ready" | "error" | "owner">("loading");
  const [retry, setRetry] = useState(0);
  const generation = useRef(0);
  const everything = filters.scope === "all";
  // Dòng toàn hệ thống không gắn với request nào.
  const requestId = everything ? undefined : filters.requestId || undefined;
  useEffect(() => {
    const update = () => setFilters(selection());
    update();
    window.addEventListener("popstate", update);
    return () => window.removeEventListener("popstate", update);
  }, []);
  useEffect(() => {
    const token = ++generation.current;
    if (!client || !projectId) return;
    const timer = setTimeout(() => {
      setPage(null);
      setState("loading");
      void client
        .audit(everything ? null : projectId, {
          source: filters.source || undefined,
          requestId,
        })
        .then((value) => {
          if (generation.current === token) {
            setPageKey(key);
            setPage(value);
            setState("ready");
          }
        })
        .catch((error: unknown) => {
          if (generation.current === token)
            setState(everything && isApiError(error, "all_projects_unavailable") ? "owner" : "error");
        });
    }, 0);
    return () => {
      clearTimeout(timer);
      if (generation.current === token) generation.current = token + 1;
    };
  }, [client, projectId, filters, everything, requestId, retry, key]);
  const sourceName = (source: string) =>
    source in m.sources ? m.sources[source as keyof typeof m.sources] : source;
  const change = (name: string, value: string) => {
    const url = new URL(window.location.href);
    if (value) url.searchParams.set(name, value);
    else url.searchParams.delete(name);
    window.history.pushState(null, "", url);
    setFilters(selection());
  };
  const more = () => {
    if (!client || !page?.nextCursor) return;
    const token = generation.current;
    setState("loading");
    void client
      .audit(everything ? null : projectId, {
        source: filters.source || undefined,
        requestId,
        cursor: page.nextCursor,
      })
      .then((next) => {
        if (generation.current !== token) return;
        setPage((old) => {
          const seen = new Set(old?.items.map((item) => `${item.source}:${item.id}`));
          return {
            items: [
              ...(old?.items ?? []),
              ...next.items.filter((item) => !seen.has(`${item.source}:${item.id}`)),
            ],
            nextCursor: next.nextCursor,
          };
        });
        setState("ready");
      })
      .catch(() => {
        if (generation.current === token) setState("error");
      });
  };
  return (
    <div className="min-w-0 space-y-6">
      <PageHeader title={m.audit} />
      <div className="flex flex-wrap gap-4">
        <SelectField label={m.scope} layout="inline">
          <Select
            aria-label={m.scope}
            value={filters.scope}
            onChange={(e) => change("scope", e.target.value)}
          >
            <option value="project">{m.project}</option>
            <option value="all">{m.all}</option>
          </Select>
        </SelectField>
        <SelectField label={m.source} layout="inline">
          <Select
            aria-label={m.source}
            value={filters.source}
            onChange={(e) => change("source", e.target.value)}
          >
            <option value="">{m.allSources}</option>
            {Object.keys(m.sources).map((s) => (
              <option key={s} value={s}>
                {sourceName(s)}
              </option>
            ))}
          </Select>
        </SelectField>
        {!everything && (
          <SelectField label={m.request} layout="inline">
            <Select
              aria-label={m.request}
              value={filters.requestId}
              onChange={(e) => change("requestId", e.target.value)}
            >
              <option value="">{m.allRequests}</option>
              {filters.requestId &&
                !snapshot?.requests.some((r) => r.data.request_id === filters.requestId) && (
                  <option value={filters.requestId}>{filters.requestId}</option>
                )}
              {snapshot?.requests.map((r) => (
                <option key={r.data.request_id} value={r.data.request_id}>
                  {r.data.key}
                </option>
              ))}
            </Select>
          </SelectField>
        )}
      </div>
      {state === "loading" && <p role="status">{m.loading}</p>}
      {state === "owner" && <p role="alert">{m.owner}</p>}
      {state === "error" && (
        <div role="alert">
          {m.error}{" "}
          <Button variant="link" className="underline" onClick={() => setRetry((n) => n + 1)}>
            {m.retry}
          </Button>
        </div>
      )}
      {page &&
        (page.items.length ? (
          <div className="overflow-x-auto rounded-xl border border-border bg-card">
            <Table stacked aria-label={m.audit} className="w-full text-left text-sm">
              <thead role="rowgroup">
                <TableRow className="h-auto border-b-0">
                  {[m.time, m.source, m.who, m.action, m.request, m.detail].map((x) => (
                    <TableHead className="p-3" key={x}>
                      {x}
                    </TableHead>
                  ))}
                </TableRow>
              </thead>
              <tbody role="rowgroup">
                {page.items.map((item) => (
                  <TableRow
                    className="h-auto border-b-0 border-t border-border"
                    key={`${item.source}:${item.id}`}
                  >
                    <TableCell className="p-3" title={item.at}>
                      {new Date(item.at).toLocaleString(locale)}
                    </TableCell>
                    <TableCell label={m.source} className="p-3">
                      {sourceName(item.source)}
                    </TableCell>
                    <TableCell label={m.who} className="p-3">
                      {item.actor.kind}
                    </TableCell>
                    <TableCell label={m.action} className="p-3">
                      {codeLabel(item.action, locale)}{" "}
                      {codeLabel(item.action, locale) !== item.action && (
                        <small className="text-muted-foreground">{item.action}</small>
                      )}
                    </TableCell>
                    <TableCell label={m.request} className="p-3">
                      {item.requestKey ? (
                        <Link className="underline" href={`/runs/${encodeURIComponent(item.requestKey)}`}>
                          {item.requestKey}
                        </Link>
                      ) : (
                        m.notRecorded
                      )}
                    </TableCell>
                    <TableCell label={m.detail} className="p-3">
                      {pairs(item.detail).map(([name, value]) => (
                        <div key={name}>
                          {name
                            .split(".")
                            .map((part) => codeLabel(part, locale))
                            .join(" · ")}{" "}
                          <small className="text-muted-foreground">{name}</small>: {codeLabel(value, locale)}{" "}
                          {codeLabel(value, locale) !== value && (
                            <small className="text-muted-foreground">{value}</small>
                          )}
                        </div>
                      ))}
                      {item.detailOmitted && <span>{m.omitted}</span>}
                    </TableCell>
                  </TableRow>
                ))}
              </tbody>
            </Table>
          </div>
        ) : (
          state === "ready" && <p>{m.empty}</p>
        ))}
      {page?.nextCursor && state === "ready" && (
        <Button variant="link" className="underline" onClick={more}>
          {m.more}
        </Button>
      )}
    </div>
  );
}
