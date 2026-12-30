"use client";
import Link from "next/link";
import { useCallback, useRef, useState } from "react";
import { useWritable } from "@/components/async-state";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogTitle, DialogTrigger } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { useLocale, useT } from "@/lib/i18n/provider";
import { ApiClientError } from "@/lib/api/errors";
import type { RequestView, UsageBudget, Versioned } from "@/lib/studio-client";
import { useCommandIntent, useStudio } from "@/lib/studio-provider";

type InputValue = Versioned & { requestId: string; limitTokens?: number; limitMinutes?: number };
export function RaiseLimit({
  request,
  budget,
  reload,
}: {
  request: RequestView;
  budget: UsageBudget | null;
  reload: () => void;
}) {
  const { client, projectId } = useStudio();
  const writable = useWritable();
  const t = useT();
  const { locale } = useLocale();
  const [open, setOpen] = useState(false);
  const [value, setValue] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [success, setSuccess] = useState(false);
  const [staleRevision, setStaleRevision] = useState<number | null>(null);
  const stale = staleRevision !== null && request.revision <= staleRevision;
  const [statusUrl, setStatusUrl] = useState<string | null>(null);
  const busyRef = useRef(false);
  const format = (n: number | null | undefined) =>
    n == null ? t("noData") : new Intl.NumberFormat(locale).format(n);
  const time = request.blockedReason === "budget_time";
  const fund = budget?.funds.find((f) => f.scope === "request");
  const dayFund = budget?.funds.find((f) => f.scope === "project_day");
  const current = time ? (budget?.time?.limitMinutes ?? null) : (fund?.limit ?? null);
  const dayShort =
    dayFund?.available != null && (fund?.available == null || dayFund.available < fund.available);
  const send = useCallback((input: InputValue) => client!.raiseBudget(input), [client]);
  const raise = useCommandIntent<InputValue, { requestId: string; revision: number }>(send);
  async function submit(event: React.FormEvent) {
    event.preventDefault();
    if (!writable || busyRef.current || stale || statusUrl || !client) return;
    const amount = Number(value);
    if (!value || !Number.isSafeInteger(amount) || amount < 1) {
      setError(t("raise.invalid"));
      return;
    }
    busyRef.current = true;
    setBusy(true);
    setError("");
    try {
      const result = await raise({
        projectId,
        requestId: request.data.request_id,
        revision: request.revision,
        etag: request.etag,
        ...(time ? { limitMinutes: amount } : { limitTokens: amount }),
      });
      if (result.kind === "recorded") {
        setOpen(false);
        setSuccess(true);
        reload();
      } else if (result.kind === "pending") setStatusUrl(result.statusUrl);
      else if (result.kind === "stale" || result.kind === "precondition_required") {
        setStaleRevision(request.revision);
        setError(t("raise.stale"));
      } else setError(t("raise.rejected"));
    } catch (error) {
      setError(
        error instanceof ApiClientError && error.code !== "response_lost"
          ? t("raise.rejected")
          : t("raise.network"),
      );
    } finally {
      busyRef.current = false;
      setBusy(false);
    }
  }
  async function follow() {
    if (!writable || !client || !statusUrl || busyRef.current) return;
    busyRef.current = true;
    setBusy(true);
    try {
      const result = await client.getCommandStatus(statusUrl);
      if (result.kind === "recorded") {
        setStatusUrl(null);
        setOpen(false);
        setSuccess(true);
        reload();
      } else if (result.kind !== "pending") {
        setStatusUrl(null);
        setError(t("raise.rejected"));
      }
    } catch {
      setError(t("raise.network"));
    } finally {
      busyRef.current = false;
      setBusy(false);
    }
  }
  return (
    <div className="mt-4 space-y-2 text-sm">
      <p>
        {time
          ? t("raise.timeReason")
          : request.blockedFund
            ? t(`raise.fund.${request.blockedFund}`)
            : t("raise.tokenReason")}
      </p>
      {!time && (request.blockedFund === "global_day" || request.blockedFund === "project_day") && (
        <Link href="/cost" className="text-link underline">
          {t("raise.fund.cost")}
        </Link>
      )}
      {time ? (
        <p>
          {t("raise.used")}: {format(budget?.time?.usedMinutes)} · {t("raise.limit")}: {format(current)}{" "}
          {t("raise.minutes")}
        </p>
      ) : (
        <>
          {[
            { label: "raise.requestFund" as const, fund },
            { label: "raise.dayFund" as const, fund: dayFund },
          ].map(({ label, fund: item }) => (
            <p key={label}>
              {t(label)}: {t("raise.used")}: {format(item?.spent)} · {t("raise.held")}: {format(item?.held)} ·{" "}
              {t("raise.limit")}: {format(item?.limit)}
            </p>
          ))}
          {dayShort && <p>{t("raise.dayShort")}</p>}
        </>
      )}
      {success && <p role="status">{t("raise.success")}</p>}
      <Dialog
        open={open}
        onOpenChange={(next) => {
          setOpen(next);
          if (next) {
            setValue(current === null ? "" : String(current));
            setError("");
          }
        }}
      >
        <DialogTrigger asChild>
          <Button disabled={!writable || (time ? !budget?.time : !fund) || stale}>{t("raise.open")}</Button>
        </DialogTrigger>
        <DialogContent>
          <DialogTitle>{t("raise.open")}</DialogTitle>
          <DialogDescription>
            {t("raise.current")}: {format(current)}
          </DialogDescription>
          <form onSubmit={(event) => void submit(event)} className="mt-4 space-y-3">
            <label htmlFor="new-limit" className="block">
              {t(time ? "raise.minutesField" : "raise.field")}
            </label>
            <Input
              id="new-limit"
              type="number"
              min="1"
              step="1"
              value={value}
              onChange={(e) => setValue(e.target.value)}
              aria-invalid={!!error}
              aria-describedby={error ? "limit-error" : undefined}
              disabled={!writable || busy || !!statusUrl || stale}
            />
            {error && (
              <p id="limit-error" role="alert">
                {error}
              </p>
            )}
            <div>
              {statusUrl ? (
                <Button type="button" disabled={!writable || busy} onClick={() => void follow()}>
                  {t("raise.follow")}
                </Button>
              ) : (
                <Button type="submit" disabled={!writable || busy || stale}>
                  {t("raise.save")}
                </Button>
              )}
            </div>
          </form>
        </DialogContent>
      </Dialog>
    </div>
  );
}
