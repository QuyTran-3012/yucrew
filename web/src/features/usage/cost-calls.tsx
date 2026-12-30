"use client";
import { Button } from "@/components/ui/button";

import Link from "next/link";
import { useEffect, useState } from "react";
import { useLocale, useT } from "@/lib/i18n/provider";
import { stageLabel } from "@/lib/registry";
import type { StudioClient, UsageCall, UsageGroup } from "@/lib/studio-client";

type Props = {
  client: StudioClient;
  projectId: string;
  by: UsageGroup;
  keyValue: string;
  from?: string;
  to?: string;
  timezone: string;
};

export function CostCalls({ client, projectId, by, keyValue, from, to, timezone }: Props) {
  const t = useT();
  const { locale } = useLocale();
  const number = (value: number | null) =>
    value === null ? t("cost.unknown") : new Intl.NumberFormat(locale).format(value);
  const [items, setItems] = useState<UsageCall[]>([]);
  const [cursor, setCursor] = useState<string | null>(null);
  const [state, setState] = useState<"loading" | "ready" | "empty" | "error">("loading");
  const [retry, setRetry] = useState(0);
  const [retryCursor, setRetryCursor] = useState<string | null>(null);
  useEffect(() => {
    let live = true;
    void client
      .usageCalls(projectId, { by, key: keyValue, from, to })
      .then((page) => {
        if (!live) return;
        setItems(page.items);
        setCursor(page.nextCursor);
        setRetryCursor(null);
        setState(page.items.length ? "ready" : "empty");
      })
      .catch(() => {
        if (live) {
          setRetryCursor(null);
          setState("error");
        }
      });
    return () => {
      live = false;
    };
  }, [by, client, from, keyValue, projectId, retry, to]);
  const more = () => {
    if (!cursor) return;
    loadMore(cursor);
  };
  const loadMore = (pageCursor: string) => {
    setState("loading");
    void client
      .usageCalls(projectId, { by, key: keyValue, cursor: pageCursor, from, to })
      .then((page) => {
        setItems((previous) => [...previous, ...page.items]);
        setCursor(page.nextCursor);
        setRetryCursor(null);
        setState("ready");
      })
      .catch(() => {
        setRetryCursor(pageCursor);
        setState("error");
      });
  };
  const retryLoad = () => {
    setState("loading");
    if (retryCursor) loadMore(retryCursor);
    else setRetry((value) => value + 1);
  };
  return (
    <div className="space-y-2">
      {items.map((call) => (
        <div
          key={call.recordId ?? call.attemptId ?? undefined}
          className="grid min-w-0 grid-cols-2 gap-x-3 gap-y-1 border-t border-border py-2 text-xs sm:grid-cols-4"
        >
          <span>
            {call.observedAt
              ? new Intl.DateTimeFormat(locale, {
                  dateStyle: "medium",
                  timeStyle: "short",
                  timeZone: timezone,
                }).format(new Date(call.observedAt))
              : t("cost.unknown")}
          </span>
          {call.source === "ask_manager" ? (
            <>
              <span>Ask Manager</span>
              <span>{locale === "vi" ? "Câu hỏi" : "Question"}</span>
              <span>{call.model ?? t("cost.unknown")}</span>
            </>
          ) : (
            <>
              <span>{call.stageId ? stageLabel(call.stageId, locale) : t("cost.unknown")}</span>
              <span>{call.taskKey ?? t("cost.wholeRequest")}</span>
              <span>
                {call.cli ?? t("cost.unknown")} · {call.model ?? t("cost.unknown")}
              </span>
            </>
          )}
          <span>
            {call.input == null && call.cacheRead == null && call.cacheWrite == null && call.output == null
              ? t("cost.usageUnknown")
              : `${t("cost.input")}: ${number(call.input)} · ${t("cost.cache")}: ${number(call.cacheRead)} + ${number(call.cacheWrite)} · ${t("cost.output")}: ${number(call.output)}`}
          </span>
          <span>{call.cost == null ? t("cost.noPrice") : `${call.cost} ${call.currency ?? ""}`}</span>
          {call.requestKey && call.attemptId && call.projectId && (
            <Link
              className="underline"
              href={`/runs/${encodeURIComponent(call.requestKey)}?attemptId=${encodeURIComponent(call.attemptId)}&project=${encodeURIComponent(call.projectId)}`}
            >
              {t("cost.openAttempt")}
            </Link>
          )}
        </div>
      ))}
      {state === "loading" && <p role="status">{t("cost.callsLoading")}</p>}
      {state === "empty" && <p>{t("cost.callsEmpty")}</p>}
      {state === "error" && <p role="alert">{t("cost.callsError")}</p>}
      {state === "error" && (
        <Button variant="link" type="button" className="underline" onClick={retryLoad}>
          {t("cost.callsRetry")}
        </Button>
      )}
      {cursor && state !== "loading" && (
        <Button variant="link" type="button" className="underline" onClick={more}>
          {t("cost.showMore")}
        </Button>
      )}
    </div>
  );
}
