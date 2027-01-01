"use client";
import Link from "next/link";
import { useEffect, useRef, useState } from "react";
import { AsyncState, WritableScope } from "@/components/async-state";
import { PageTabs } from "@/components/page-tabs";
import { en as choiceEn, vi as choiceVi } from "./choice-messages";
import { PageHeader } from "@/components/page-header";
import { Button } from "@/components/ui/button";
import { AccountAdd } from "./account-add";
import { AccountNotices } from "./account-notices";
import { en as accountEn, vi as accountVi } from "./account-messages";
import { Card } from "@/components/ui/card";
import { Table, TableCell, TableHead, TableRow } from "@/components/ui/table";
import { useStudio } from "@/lib/studio-provider";
import { useLocale, useT } from "@/lib/i18n/provider";
import type { RuntimeView } from "@/lib/studio-client";
import type { AccountsView, AccountCli } from "@/lib/accounts";
import type { components } from "@/generated/api";
import { AccountList } from "./account-list";
import { AccountSignin } from "./account-signin";
import { AccountForm } from "./account-form";
import { stageLabel } from "@/lib/registry";
import { CliProfiles } from "./cli-profiles";

export function Runtime() {
  const { client, status, lastSyncedAt, refresh, snapshot } = useStudio();
  const { locale } = useLocale();
  const t = useT();
  const vi = locale === "vi";
  const running = vi ? "Đang chạy" : "Running now";
  const [data, setData] = useState<RuntimeView | null>(null);
  const [accounts, setAccounts] = useState<AccountsView | null>(null);
  const [adding, setAdding] = useState(false);
  const addTrigger = useRef<HTMLButtonElement>(null);
  const closeAdd = () => {
    setAdding(false);
    requestAnimationFrame(() => addTrigger.current?.focus());
  };
  const reconnectTrigger = useRef<HTMLElement | null>(null);
  const closeReconnect = () => {
    setReconnect(null);
    requestAnimationFrame(() => reconnectTrigger.current?.focus());
  };
  const [reconnect, setReconnect] = useState<{
    account: components["schemas"]["ManagedAccountView"];
    cli: AccountCli;
  } | null>(null);
  const [failed, setFailed] = useState(false);
  const [retry, setRetry] = useState(0);
  useEffect(() => {
    if (!client) return;
    let live = true;
    void Promise.all([client.runtime(), client.accounts()]).then(
      ([value, accountValue]) => {
        if (live) {
          setData(value);
          setAccounts(accountValue);
          setFailed(false);
        }
      },
      () => {
        if (live) setFailed(true);
      },
    );
    return () => {
      live = false;
    };
  }, [client, retry, snapshot?.streamSeq]);
  // Worker vừa khởi động lại: trang tự mở khóa, không cần tải lại.
  const noWorker = data !== null && data.slots.inUse === null;
  useEffect(() => {
    if (!noWorker) return;
    const timer = window.setInterval(() => setRetry((n) => n + 1), 5000);
    return () => window.clearInterval(timer);
  }, [noWorker]);
  // Lấy danh sách hoặc gọi thử chạy nền ở worker: đọc lại tới khi xong, kể cả sau khi tải lại trang.
  const checking = !!accounts?.clis.some((g) => g.accounts.some((a) => a.modelJob));
  useEffect(() => {
    if (!checking) return;
    const timer = window.setInterval(() => setRetry((n) => n + 1), 3000);
    return () => window.clearInterval(timer);
  }, [checking]);
  const state =
    status === "loading" || !client
      ? status
      : failed
        ? data
          ? "stale"
          : "error"
        : !data || !accounts
          ? "loading"
          : status === "stale" || status === "offline"
            ? status
            : "ready";
  const date = (value: string | null) =>
    value && Number.isFinite(Date.parse(value))
      ? new Intl.DateTimeFormat(locale, { dateStyle: "medium", timeStyle: "short" }).format(new Date(value))
      : t("runtime.noData");
  const retryNow = () => {
    setRetry((n) => n + 1);
    void refresh();
  };
  return (
    <div className="min-w-0 space-y-6">
      <PageHeader
        title={t("runtime.title")}
        description={(vi ? accountVi : accountEn).intro}
        actions={
          <Button
            ref={addTrigger}
            disabled={state !== "ready" || data?.slots.inUse == null}
            onClick={() => setAdding(true)}
          >
            {vi ? "Thêm tài khoản" : "Add account"}
          </Button>
        }
      />
      <AsyncState status={state} onRetry={retryNow} lastSyncedAt={lastSyncedAt}>
        {data && accounts && (
          <>
            <AccountNotices accounts={accounts} runtime={data} />
            <PageTabs
              label={t("runtime.title")}
              tabs={[
                {
                  id: "accounts",
                  label: vi ? "Tài khoản" : "Accounts",
                  content: accounts.clis.some((g) => g.accounts.length > 0) ? (
                    <>
                      <WritableScope writable={state === "ready" && data.slots.inUse !== null}>
                        <AccountList
                          accounts={accounts}
                          runtime={data}
                          onReload={() => setRetry((n) => n + 1)}
                          onReconnect={(account, cli) => {
                            reconnectTrigger.current = document.activeElement as HTMLElement;
                            setReconnect({ account, cli });
                          }}
                        />
                      </WritableScope>
                      <p className="text-sm">
                        {vi
                          ? "Việc nào dùng tài khoản nào: xem và sửa ở "
                          : "Which work uses which account: "}
                        <Link className="text-link underline" href="/workspace/assignments">
                          {t("assignments.title")}
                        </Link>
                      </p>
                    </>
                  ) : (
                    <p>{(vi ? choiceVi : choiceEn).empty}</p>
                  ),
                },
                {
                  id: "cli",
                  label: vi ? "CLI và điều phối" : "CLI and scheduling",
                  attention: {
                    count: data.profiles.filter((p) => p.status === "blocked" || p.status === "revoked")
                      .length,
                    label: vi ? "mục cần xem" : "to check",
                  },
                  content: (
                    <div className="space-y-5">
                      <Card className="min-w-0 space-y-4 rounded-[14px] p-5">
                        <h2 className="text-base font-semibold">{running}</h2>
                        {data.running.length === 0 ? (
                          <p>{vi ? "Không có lượt nào đang chạy" : "Nothing is running"}</p>
                        ) : (
                          <div
                            role="region"
                            aria-label={running}
                            tabIndex={0}
                            className="min-w-0 overflow-x-auto [&>div]:overflow-visible focus-visible:outline-3 focus-visible:outline-ring"
                          >
                            <Table stacked aria-label={running} className="min-w-[600px] text-left">
                              <thead role="rowgroup">
                                <TableRow>
                                  {(vi
                                    ? ["Lượt chạy", "Bước", "CLI và model", "Bắt đầu", "Nhịp gần nhất"]
                                    : ["Run", "Stage", "CLI and model", "Since", "Last heartbeat"]
                                  ).map((label) => (
                                    <TableHead key={label} className="p-3">
                                      {label}
                                    </TableHead>
                                  ))}
                                </TableRow>
                              </thead>
                              <tbody role="rowgroup">
                                {data.running.map((item, index) => (
                                  <TableRow key={index}>
                                    <TableCell className="p-3">
                                      <Link
                                        className="text-link underline"
                                        href={`/runs/${encodeURIComponent(item.requestKey)}?project=${encodeURIComponent(item.projectId)}`}
                                      >
                                        {item.projectName} · {item.requestKey}
                                      </Link>
                                    </TableCell>
                                    <TableCell label={vi ? "Bước" : "Stage"} className="p-3">
                                      {[stageLabel(item.stageId, locale), item.taskKey]
                                        .filter(Boolean)
                                        .join(" · ")}
                                    </TableCell>
                                    <TableCell label={vi ? "CLI và model" : "CLI and model"} className="p-3">
                                      {[item.cli, item.model, item.accountLabel]
                                        .filter(Boolean)
                                        .join(" · ") || t("runtime.noData")}
                                    </TableCell>
                                    <TableCell label={vi ? "Bắt đầu" : "Since"} className="p-3">
                                      {date(item.startedAt)}
                                    </TableCell>
                                    <TableCell
                                      label={vi ? "Nhịp gần nhất" : "Last heartbeat"}
                                      className="p-3"
                                    >
                                      {date(item.heartbeatAt)}
                                    </TableCell>
                                  </TableRow>
                                ))}
                              </tbody>
                            </Table>
                          </div>
                        )}
                        {data.runningTotal > data.running.length && (
                          <p>
                            {vi
                              ? `và ${data.runningTotal - data.running.length} lượt khác`
                              : `and ${data.runningTotal - data.running.length} more`}
                          </p>
                        )}
                      </Card>
                      {!data.profiles.length ? (
                        <Card className="min-w-0 space-y-4 rounded-[14px] p-5">
                          <h2 className="text-base font-semibold">{t("runtime.cli")}</h2>
                          <p>{t("runtime.emptyProfiles")}</p>
                        </Card>
                      ) : (
                        <CliProfiles
                          profiles={data.profiles}
                          writable={state === "ready" && data.slots.inUse !== null}
                          refresh={() => {
                            setRetry((n) => n + 1);
                            void refresh();
                          }}
                        />
                      )}
                      <Card className="min-w-0 space-y-4 rounded-[14px] p-5">
                        <h2 className="text-base font-semibold">{t("runtime.sandbox")}</h2>
                        <p>
                          {data.slots.inUse === null
                            ? t("runtime.noWorker")
                            : t("runtime.slots", { used: data.slots.inUse, limit: data.slots.limit })}
                        </p>
                      </Card>
                    </div>
                  ),
                },
              ]}
            />
          </>
        )}
      </AsyncState>
      {adding && accounts && (
        <AccountAdd
          accounts={accounts.clis.flatMap((g) => g.accounts)}
          claudePasteEnabled={accounts.claudePasteEnabled}
          onClose={closeAdd}
          onDone={() => {
            closeAdd();
            setRetry((n) => n + 1);
          }}
        />
      )}
      {reconnect &&
        accounts &&
        (reconnect.account.kind === "chatgpt" ||
        reconnect.account.kind === "setup_token" ||
        reconnect.account.kind === "claude_login" ? (
          <AccountSignin
            cli={reconnect.cli}
            account={reconnect.account}
            claudePasteEnabled={accounts.claudePasteEnabled}
            accounts={accounts.clis.find((g) => g.cli === reconnect.cli)?.accounts ?? []}
            onClose={closeReconnect}
            onDone={() => {
              closeReconnect();
              setRetry((n) => n + 1);
            }}
          />
        ) : (
          reconnect.account.kind === "api_key" && (
            <AccountForm
              cli={reconnect.cli}
              mode={reconnect.account.kind}
              account={reconnect.account}
              accounts={accounts.clis.find((g) => g.cli === reconnect.cli)?.accounts ?? []}
              onClose={closeReconnect}
              onDone={() => {
                closeReconnect();
                setRetry((n) => n + 1);
              }}
            />
          )
        ))}
    </div>
  );
}
