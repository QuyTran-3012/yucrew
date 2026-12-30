"use client";
import { useEffect, useState } from "react";
import { Card } from "@/components/ui/card";
import { quotaTime } from "@/features/requests/quota-wait";
import { useLocale } from "@/lib/i18n/provider";
import { useStudio } from "@/lib/studio-provider";
import type { AccountsView } from "@/lib/accounts";
import type { RuntimeView, ServiceHealth } from "@/lib/studio-client";
import { en, vi } from "./choice-messages";
export function AccountNotices({ accounts, runtime }: { accounts: AccountsView; runtime: RuntimeView }) {
  const { locale } = useLocale();
  const m = locale === "vi" ? vi : en;
  const { client } = useStudio();
  const [health, setHealth] = useState<ServiceHealth | null>(null);
  useEffect(() => {
    let live = true;
    if (client)
      void client.serviceHealth().then(
        (v) => {
          if (live) setHealth(v);
        },
        () => {
          if (live) setHealth(null);
        },
      );
    return () => {
      live = false;
    };
  }, [client, accounts]); // đọc lại cùng nhịp với danh sách tài khoản
  const all = accounts.clis.flatMap((c) => c.accounts);
  const enabled = all.filter((a) => a.enabled);
  const out = accounts.clis.filter((c) => {
    const active = c.accounts.filter((a) => a.enabled);
    return active.length > 0 && active.every((a) => a.state === "quota");
  });
  const allOut = enabled.length > 0 && enabled.every((a) => a.state === "quota");
  const strong = runtime.roles.flatMap((r) => r.choices).filter((c) => c.tier === "strong");
  const noStrong =
    enabled.length > 0 &&
    strong.length > 0 &&
    strong.every(
      (c) =>
        !c.account &&
        (c.reason === "model_missing" ||
          c.reason === "model_not_allowed" ||
          c.reason === "model_off" ||
          c.reason === "model_not_checked"),
    );
  const next = (items: typeof all) => {
    const dates = items
      .map((a) => a.nextTryAt)
      .filter((d): d is string => !!d && Number.isFinite(Date.parse(d)))
      .sort((a, b) => Date.parse(a) - Date.parse(b));
    return dates[0] ? `${m.next}: ${quotaTime(dates[0], locale)}.` : null;
  };
  const note = (title: string, detail: string, extra?: string | null, danger = false) => (
    <div
      role="status"
      className={`rounded-md border p-4 ${danger ? "border-danger bg-danger-surface text-danger" : "border-warning bg-warning-surface text-warning"}`}
    >
      <strong>{title}</strong>
      <p>
        {detail} {extra}
      </p>
    </div>
  );
  return (
    <div className="space-y-4">
      {health &&
        health.worker !== "ok" &&
        note(
          m.worker,
          m.workerDetail,
          health.lastSeenAt ? `${new Date(health.lastSeenAt).toLocaleString(locale)}` : null,
        )}
      {!allOut &&
        out.map((c) => {
          const name = c.cli === "claude" ? "Claude" : "Codex";
          return (
            <div key={c.cli}>
              {note(m.cliOut(name), m.cliDetail(name), next(c.accounts.filter((a) => a.enabled)))}
            </div>
          );
        })}
      {allOut && note(m.allOut, m.allDetail, next(enabled))}
      {noStrong && note(m.strongMissing, m.strongDetail, null, true)}
      {all.length === 0 && (
        <Card>
          <h2 className="text-base font-semibold">{m.empty}</h2>
          <p>{m.emptyDetail}</p>
        </Card>
      )}
    </div>
  );
}
