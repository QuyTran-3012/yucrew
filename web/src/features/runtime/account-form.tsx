"use client";

import { Select, SelectField } from "@/components/ui/select";
import { useEffect, useRef, useState } from "react";
import { Button } from "@/components/ui/button";
import { Textarea } from "@/components/ui/textarea";
import { Input } from "@/components/ui/input";
import { Dialog, DialogContent, DialogTitle } from "@/components/ui/dialog";
import { useStudio } from "@/lib/studio-provider";
import { useLocale } from "@/lib/i18n/provider";
import type { AccountCli, AccountDraftBody, AccountResult, DraftView } from "@/lib/accounts";
import type { components } from "@/generated/api";
import { en, vi } from "./form-messages";
type Account = components["schemas"]["ManagedAccountView"];
type Props = {
  cli: AccountCli;
  mode: "api_key";
  account?: Account;
  accounts: Account[];
  onClose(): void;
  onDone(id: string): void;
};
function splitUrl(value: string) {
  try {
    const u = new URL(value);
    return u.protocol === "https:" && !u.username && !u.password && !u.search && !u.hash
      ? { customOrigin: u.origin, apiPath: u.pathname || "/" }
      : null;
  } catch {
    return null;
  }
}
export function AccountForm({ cli: initial, mode, account, accounts, onClose, onDone }: Props) {
  const { client, status } = useStudio();
  const { locale } = useLocale();
  const m = locale === "vi" ? vi : en;
  const [label, setLabel] = useState(account?.label ?? "");
  const [cli, setCli] = useState<AccountCli>(initial);
  const [custom, setCustom] = useState(!!account?.customOrigin);
  const [url, setUrl] = useState(account?.customOrigin ? account.customOrigin + (account.apiPath ?? "") : "");
  const [secret, setSecret] = useState("");
  const [auth, setAuth] = useState<"bearer" | "x_api_key">(
    account?.authStyle === "bearer" ? "bearer" : "x_api_key",
  );
  const [modelText, setModelText] = useState("");
  const [draft, setDraft] = useState<DraftView | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [retry, setRetry] = useState<(() => void) | null>(null);
  const [changed, setChanged] = useState(false);
  const active = useRef(true);
  const generation = useRef(0);
  const draftRef = useRef<DraftView | null>(null);
  const heading = useRef<HTMLHeadingElement>(null);
  const offline = status === "offline" || !client;
  const duplicate = accounts.some(
    (a) => a.id !== account?.id && a.label.trim().toLocaleLowerCase() === label.trim().toLocaleLowerCase(),
  );
  const parsed = custom ? splitUrl(url) : null;
  const names = modelText
    .split("\n")
    .map((name) => name.trim())
    .filter(Boolean);
  const ready = !!label.trim() && !duplicate && !!secret && names.length <= 5 && (!custom || !!parsed);
  const setCurrent = (value: DraftView | null) => {
    draftRef.current = value;
    setDraft(value);
  };
  useEffect(() => {
    heading.current?.focus();
    active.current = true;
    return () => {
      active.current = false;
    };
  }, []);
  async function cancel(value: DraftView) {
    if (!client || value.saveState !== null) return;
    try {
      const latest = await client.accountDraft(value.id);
      if (latest.saveState === null)
        await client.cancelAccountDraft({ id: latest.id, revision: latest.revision }, crypto.randomUUID());
    } catch {
      /* Bản nháp tự hết hạn. */
    }
  }
  function invalidate() {
    generation.current++;
    const previous = draftRef.current;
    setCurrent(null);
    setRetry(null);
    setError(null);
    setChanged(true);
    if (previous) void cancel(previous);
  }
  function close() {
    generation.current++;
    const previous = draftRef.current;
    setSecret("");
    setRetry(null);
    setCurrent(null);
    if (previous) void cancel(previous);
    onClose();
  }
  useEffect(() => {
    if (!client || !draft || (draft.saveState !== "saving" && !["pending", "checking"].includes(draft.state)))
      return;
    const version = generation.current;
    const timer = setTimeout(() => {
      void client
        .accountDraft(draft.id)
        .then((value) => {
          if (!active.current || version !== generation.current) return;
          setCurrent(value);
          if (value.saveState === "saved" && value.savedAccountId) {
            setSecret("");
            onDone(value.savedAccountId);
          }
          if (value.saveState === "failed")
            setError(value.resultCode && value.resultCode !== "ok" ? value.resultCode : "save_failed");
        })
        .catch(() => {
          if (active.current && version === generation.current) {
            setError("uncertain");
            setCurrent({ ...draft });
          }
        });
    }, 2000);
    return () => clearTimeout(timer);
  }, [client, draft, onDone]);
  async function run<T>(
    action: (key: string) => Promise<AccountResult<T>>,
    accept: (value: T) => void,
    key = crypto.randomUUID(),
    abandoned?: (value: T) => void,
  ) {
    setBusy(true);
    setError(null);
    setRetry(null);
    try {
      const result = await action(key);
      if (!active.current) {
        if (result.kind === "recorded") abandoned?.(result.value);
        return;
      }
      if (result.kind === "recorded") accept(result.value);
      else if (result.kind === "stale") {
        setError("stale");
        const old = draftRef.current;
        setCurrent(null);
        if (old) void cancel(old);
      } else if (result.kind === "refused") setError(result.code);
      else {
        setError("uncertain");
        setRetry(() => () => {
          void run(action, accept, key, abandoned);
        });
      }
    } catch {
      if (active.current) {
        setError("uncertain");
        setRetry(() => () => {
          void run(action, accept, key, abandoned);
        });
      }
    } finally {
      if (active.current) setBusy(false);
    }
  }
  function check() {
    if (!client || !ready) return;
    const version = ++generation.current;
    const old = draftRef.current;
    setCurrent(null);
    if (old) void cancel(old);
    const body: AccountDraftBody = {
      provider: cli === "claude" ? "anthropic" : "openai",
      kind: mode,
      label: label.trim(),
      credential: secret,
      models: account ? [] : names,
      purpose: "save",
      ...(account ? { accountId: account.id } : {}),
      ...(parsed && mode === "api_key" ? parsed : {}),
      ...(cli === "claude" && mode === "api_key" ? { authStyle: auth } : {}),
    };
    void run(
      (key) => client.createAccountDraft(body, key),
      (value) => {
        if (version !== generation.current) {
          void cancel(value);
          return;
        }
        setCurrent(value);
        setChanged(false);
      },
      undefined,
      (value) => {
        void cancel(value);
      },
    );
  }
  function save() {
    if (!client || !draft) return;
    const current = draft;
    void run(
      (key) =>
        client.saveAccountDraft(
          { id: current.id, revision: current.revision, fingerprint: current.fingerprint },
          key,
        ),
      () => {
        setSecret("");
        setCurrent({ ...current, saveState: "saving" });
      },
    );
  }
  const message = (code: string) =>
    code in m
      ? m[code as keyof typeof m]
      : `${m.unknown} ${/^[a-z0-9_]{1,60}$/.test(code) ? code : "unknown"}`;
  const lines = draft?.result?.lines ?? [];
  const complete = draft?.state === "checked" && draft.resultCode === "ok";
  const checks = [lines.includes("address"), lines.includes("key") || lines.includes("none")];
  const failure =
    draft?.state === "failed" ||
    (!!draft?.resultCode && draft.resultCode !== "ok" && draft.saveState !== "saving");
  const stop = checks.findIndex((v) => !v);
  const title = account
    ? `${locale === "vi" ? "Nhập key mới: " : "Replace key: "}${account.label}`
    : `${locale === "vi" ? "Thêm" : "Add"} API key`;
  return (
    <Dialog
      open
      onOpenChange={(open) => {
        if (!open) close();
      }}
    >
      <DialogContent aria-describedby={undefined}>
        <DialogTitle ref={heading} tabIndex={-1}>
          {title}
        </DialogTitle>
        <div className="space-y-4">
          <fieldset disabled={busy || draft?.saveState === "saving"} className="space-y-4">
            {mode === "api_key" && (
              <SelectField label={m.provider} layout="stacked">
                <Select
                  value={`${cli}:${custom ? "custom" : "default"}`}
                  onChange={(e) => {
                    invalidate();
                    const [nextCli, kind] = e.target.value.split(":") as [AccountCli, string];
                    const next = kind === "custom";
                    setCustom(next);
                    setSecret("");
                    if (nextCli === "claude") setAuth(next ? "bearer" : "x_api_key");
                    if (nextCli !== cli) {
                      // Hai nguồn không chung tên model.
                      setCli(nextCli);
                      setModelText("");
                    }
                  }}
                  className="w-full"
                >
                  {(account ? [cli] : (["claude", "codex"] as const)).map((value) => (
                    <option key={value} value={`${value}:default`}>
                      {value === "claude" ? "Anthropic" : "OpenAI"}
                    </option>
                  ))}
                  {(account ? [cli] : (["claude", "codex"] as const)).map((value) => (
                    <option key={value} value={`${value}:custom`}>
                      {value === "claude" ? m.customAnthropic : m.customOpenai}
                    </option>
                  ))}
                </Select>
              </SelectField>
            )}
            <label className="block">
              {m.name}
              <Input
                className="block w-full"
                value={label}
                readOnly={!!account}
                maxLength={40}
                onChange={(e) => {
                  invalidate();
                  setLabel(e.target.value);
                }}
              />
            </label>
            {mode === "api_key" && custom && (
              <label className="block">
                Base URL
                <Input
                  className="block w-full"
                  type="url"
                  value={url}
                  onChange={(e) => {
                    invalidate();
                    setUrl(e.target.value);
                    setSecret("");
                  }}
                  aria-invalid={!!url && !parsed}
                />
                <small>{m.urlHint}</small>
              </label>
            )}
            <label className="block">
              {m.secret}
              <Input
                className="block w-full"
                type="password"
                aria-label={m.secret}
                autoComplete="off"
                value={secret}
                onChange={(e) => {
                  invalidate();
                  setSecret(e.target.value);
                }}
              />
              <small>{m.secretHint}</small>
            </label>
            {mode === "api_key" && cli === "claude" && (
              <SelectField label={m.auth} layout="stacked">
                <Select
                  className="w-full"
                  value={auth}
                  onChange={(e) => {
                    invalidate();
                    setAuth(e.target.value as "bearer" | "x_api_key");
                  }}
                >
                  <option value="x_api_key">x-api-key</option>
                  <option value="bearer">Bearer</option>
                </Select>
              </SelectField>
            )}
            {!account && (
              <label className="block">
                {m.models}
                <Textarea
                  aria-label={m.models}
                  aria-describedby={names.length > 5 ? "models-hint models-limit" : "models-hint"}
                  className="block w-full"
                  value={modelText}
                  onChange={(e) => {
                    invalidate();
                    setModelText(e.target.value);
                  }}
                />
                <small id="models-hint">{m.modelsHint}</small>
                {names.length > 5 && (
                  <p id="models-limit" role="alert">
                    {m.modelsLimit}
                  </p>
                )}
              </label>
            )}
          </fieldset>
          <div aria-live="polite">
            {draft?.result ? (
              <ul>
                {[m.addressLine, m.keyLine].map((line, i) => (
                  <li key={line}>
                    {checks[i] ? m.passed : failure && i === stop ? m.failed : m.notRun}: {line}
                    {i === 1 && lines.includes("none") ? ` · ${m.none}` : ""}
                  </li>
                ))}
                {draft.result.models.map((item) => (
                  <li key={item.model}>
                    {item.model}:{" "}
                    {item.status === "available"
                      ? m.modelOn
                      : item.status === "not_allowed"
                        ? m.modelFailed
                        : m.notRun}
                  </li>
                ))}
              </ul>
            ) : (
              <p>
                {draft
                  ? draft.saveState === "saving"
                    ? m.saving
                    : m.checking
                  : changed
                    ? m.changed
                    : m.hint}
              </p>
            )}
            {failure && draft?.resultCode && <p>{message(draft.resultCode)}</p>}
          </div>
          {offline && <p role="status">{m.offline}</p>}
          {error && (
            <p role="alert">
              {message(error)}{" "}
              {retry && (
                <Button disabled={offline || busy} onClick={retry}>
                  {m.retry}
                </Button>
              )}
            </p>
          )}
          <div className="flex justify-end gap-2">
            <Button variant="outline" onClick={close}>
              {m.cancel}
            </Button>
            <Button disabled={offline || busy || !ready || draft?.saveState === "saving"} onClick={check}>
              {m.check}
            </Button>
            <Button disabled={offline || busy || !complete || draft?.saveState !== null} onClick={save}>
              {m.save}
            </Button>
          </div>
        </div>
      </DialogContent>
    </Dialog>
  );
}
