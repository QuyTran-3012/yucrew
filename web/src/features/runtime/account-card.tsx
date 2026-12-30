"use client";
import { CheckCircle2, ChevronRight, CircleHelp, CircleOff, Clock, RefreshCw } from "lucide-react";
import { useId } from "react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { Switch } from "@/components/ui/switch";
import { useLocale } from "@/lib/i18n/provider";
import type { AccountCli } from "@/lib/accounts";
import type { components } from "@/generated/api";
import { en, vi } from "./account-messages";

type Account = components["schemas"]["ManagedAccountView"];

/** Tên model thuộc dòng mạnh: chỉ để nhắc là tốn hơn, không chặn. */
const costly = (model: string) => /sol|astra|opus|fable/i.test(model);

export function AccountCard({
  account,
  cli,
  order,
  cliReady,
  quotaBack,
  locked: busyOrReadOnly,
  expanded,
  message,
  explain,
  onToggle,
  onReconnect,
  onCheck,
  onList,
  onAllow,
  onAddModel,
  onManage,
}: {
  account: Account;
  cli: AccountCli;
  order: number | null;
  cliReady: boolean;
  /** Giờ mở lại quota đã qua. */
  quotaBack: boolean;
  locked: boolean;
  expanded: boolean;
  message: React.ReactNode;
  explain(code: string): string;
  onToggle(): void;
  onReconnect(): void;
  onCheck(): void;
  onList(): void;
  onAllow(model: string, allowed: boolean): void;
  onAddModel(): void;
  onManage(): void;
}) {
  const { locale } = useLocale();
  const m = locale === "vi" ? vi : en;
  const listId = useId();
  const job = account.modelJob;
  const locked = busyOrReadOnly || account.kind === "setup_token";
  // Một tài khoản chỉ có một việc kiểm mỗi lúc, và cần đăng nhập rảnh để gọi thử.
  const modelLocked =
    locked || job !== null || account.busy || account.state === "off" || account.state === "needs_signin";
  const allowed = account.models.filter((model) => model.allowed);
  const untested = account.state === "active" && account.models.length === 0;
  const date = (value: string | null) =>
    value && Number.isFinite(Date.parse(value))
      ? new Intl.DateTimeFormat(locale, { dateStyle: "medium", timeStyle: "short" }).format(new Date(value))
      : m.none;
  const state = untested
    ? m.notTested
    : account.state === "quota" && account.quotaResetAt
      ? quotaBack
        ? m.quotaBack
        : `${m.quotaUntil} ${date(account.quotaResetAt)}`
      : account.state === "rate_limited" && account.rateLimitedUntil
        ? `${m.rateUntil} ${date(account.rateLimitedUntil)}`
        : m[account.state];
  const tone = untested
    ? "bg-info-surface text-info"
    : account.state === "active"
      ? "bg-success-surface text-success"
      : account.state === "off"
        ? "bg-muted text-muted-foreground"
        : "bg-warning-surface text-warning";
  const Icon = untested
    ? CircleHelp
    : account.state === "active"
      ? CheckCircle2
      : account.state === "off"
        ? CircleOff
        : Clock;
  const kind =
    account.kind === "claude_login"
      ? m.claudeLogin
      : account.kind === "setup_token"
        ? m.claudeSubscription
        : account.kind === "chatgpt"
          ? m.chatgptSubscription
          : account.kind === "api_key"
            ? account.customOrigin
              ? m.customKey
              : cli === "claude"
                ? "Anthropic API key"
                : "OpenAI API key"
            : m.none;
  const label = (text: string) => `${text} ${account.label}`;
  const byName = account.kind === "claude_login";
  return (
    <Card className="min-w-0 space-y-4 p-5">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="min-w-0">
          <h2 className="font-semibold break-words">{account.label}</h2>
          <p className="text-sm text-muted-foreground">
            {cli === "claude" ? "Claude" : "Codex"} · {kind}
            {order !== null && ` · ${m.order} ${order}`}
          </p>
        </div>
        <Badge className={`items-center gap-1 ${tone}`}>
          <Icon size={14} aria-hidden="true" /> {state}
        </Badge>
      </div>
      {!cliReady && <p className="text-sm text-warning">{m.notReady}</p>}
      <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-1 text-sm">
        <dt className="text-muted-foreground">{m.running}</dt>
        <dd>
          {account.runningCount} / {account.maxParallel} {m.atOnce}
        </dd>
        <dt className="text-muted-foreground">{m.last}</dt>
        <dd>{account.lastRunAt ? date(account.lastRunAt) : m.never}</dd>
      </dl>
      <div className="space-y-2">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h3>
            <button
              type="button"
              aria-expanded={expanded}
              aria-controls={listId}
              className="flex min-h-8 items-center gap-1 rounded-md text-left focus-visible:outline-3 focus-visible:outline-ring"
              onClick={onToggle}
            >
              <ChevronRight
                size={16}
                aria-hidden="true"
                className={`transition-transform motion-reduce:transition-none ${expanded ? "rotate-90" : ""}`}
              />
              <strong>{m.models}</strong>
              {account.models.length > 0 && (
                <>
                  {" "}
                  <span className="text-sm text-muted-foreground">
                    {m.allowedOf(allowed.length, account.models.length)}
                  </span>
                </>
              )}{" "}
              <span className="sr-only">{account.label}</span>
            </button>
          </h3>
          <Button
            variant="outline"
            size="sm"
            disabled={modelLocked}
            aria-label={label(byName ? m.addModel : m.getList)}
            onClick={byName ? onAddModel : onList}
          >
            {!byName && <RefreshCw size={14} aria-hidden="true" />} {byName ? m.addModel : m.getList}
          </Button>
        </div>
        {job && (
          <p role="status" className="text-sm text-info">
            {job.kind === "list" ? m.gettingList : m.testing}
          </p>
        )}
        {account.busy && !job && <p className="text-sm text-muted-foreground">{m.busyModels}</p>}
        <div id={listId}>
          {expanded ? (
            <>
              <ul className="divide-y divide-border">
                {account.models.map((model) => (
                  <li key={model.model} className="flex items-center justify-between gap-3 py-2 text-sm">
                    <div className="min-w-0">
                      <code className="break-all">{model.model}</code>
                      {costly(model.model) && <span className="text-muted-foreground"> · {m.costly}</span>}
                      <p
                        className={
                          model.status === "available"
                            ? "text-success"
                            : model.status === "not_allowed"
                              ? "text-danger"
                              : "text-muted-foreground"
                        }
                      >
                        {model.status === "available"
                          ? m.available
                          : model.status === "not_allowed"
                            ? m.not_allowed
                            : m.not_checked}
                        {model.source !== "provider_list" && model.checkedAt && (
                          <span className="text-muted-foreground">
                            {" "}
                            · {m.lastTest} {date(model.checkedAt)}
                          </span>
                        )}
                      </p>
                      {model.reasonCode && (
                        <p className="text-muted-foreground">{explain(model.reasonCode)}</p>
                      )}
                    </div>
                    <Switch
                      checked={model.allowed}
                      aria-label={`${m.allow} ${model.model} · ${account.label}`}
                      // Tắt thì không cần gọi thử, nên tài khoản đang tắt vẫn tắt được model.
                      disabled={model.allowed ? locked : modelLocked}
                      onClick={() => onAllow(model.model, !model.allowed)}
                    />
                  </li>
                ))}
              </ul>
              {!account.models.length && <p className="text-sm text-muted-foreground">{m.noList}</p>}
              <div className="mt-2 flex flex-wrap items-center justify-between gap-2">
                <small className="text-muted-foreground">{m.listNote}</small>
                {!byName && (
                  <Button
                    variant="link"
                    className="h-auto p-0 underline"
                    disabled={modelLocked}
                    aria-label={label(m.addModel)}
                    onClick={onAddModel}
                  >
                    {m.addModel}
                  </Button>
                )}
              </div>
            </>
          ) : (
            <p className="flex flex-wrap gap-2 text-sm">
              {allowed.map((model) => (
                <code key={model.model} className="rounded-md bg-muted px-2 py-1 break-all">
                  {model.model}
                </code>
              ))}
              {!allowed.length && (
                <span className="text-muted-foreground">{account.models.length ? m.noneOn : m.noList}</span>
              )}
            </p>
          )}
        </div>
      </div>
      {message}
      <div className="flex flex-wrap gap-2">
        {account.state === "needs_signin" && (
          <Button
            size="sm"
            disabled={busyOrReadOnly}
            aria-label={label(account.kind === "api_key" ? m.replace : m.reconnect)}
            onClick={onReconnect}
          >
            {account.kind === "api_key" ? m.replace : m.reconnect}
          </Button>
        )}
        <Button
          variant={untested ? "default" : "outline"}
          size="sm"
          disabled={locked || !account.kind || job !== null}
          aria-label={label(m.check)}
          onClick={onCheck}
        >
          {m.check}
        </Button>
        <Button variant="ghost" size="sm" aria-label={label(m.manage)} onClick={onManage}>
          {m.manage}
        </Button>
      </div>
    </Card>
  );
}
