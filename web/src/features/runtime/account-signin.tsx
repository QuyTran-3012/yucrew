"use client";
import { useCallback, useEffect, useRef, useState } from "react";
import { CopyButton } from "@/components/copy-button";
import { RadioCard } from "@/components/radio-card";
import { Alert } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Dialog, DialogContent, DialogTitle } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { useLocale } from "@/lib/i18n/provider";
import { useStudio } from "@/lib/studio-provider";
import type { AccountCli, AccountResult, SigninView } from "@/lib/accounts";
import type { components } from "@/generated/api";
import { en, vi } from "./signin-messages";

type Account = components["schemas"]["ManagedAccountView"];
type Props = {
  cli: AccountCli;
  account?: Account;
  accounts: Account[];
  resume?: SigninView;
  claudePasteEnabled?: boolean;
  onClose(): void;
  onDone(accountId: string): void;
};
const isOpen = (v: SigninView) => ["starting", "waiting", "checking"].includes(v.state);
export function defaultMethod(cli: AccountCli, host: string): "browser" | "device" | "paste" {
  return host === "localhost" || host.endsWith(".localhost")
    ? "browser"
    : cli === "codex"
      ? "device"
      : "paste";
}
function safeLink(link: string | null, cli: AccountCli, method: string) {
  if (!link) return null;
  try {
    const url = new URL(link);
    if (cli === "claude" && (method === "browser" || method === "paste")) {
      const redirects = url.searchParams.getAll("redirect_uri");
      if (redirects.length !== 1) return null;
      if (method === "paste") {
        if (
          url.pathname !== "/oauth/authorize" ||
          redirects[0] !== "https://platform.claude.com/oauth/code/callback"
        )
          return null;
      } else {
        const match = /^http:\/\/localhost:([1-9]\d{0,4})\/callback$/.exec(redirects[0]);
        if (url.pathname !== "/cai/oauth/authorize" || !match || Number(match[1]) > 65535) return null;
      }
    }
    return url.protocol === "https:" &&
      url.hostname ===
        (cli === "claude" ? (method === "browser" ? "claude.com" : "claude.ai") : "auth.openai.com") &&
      !url.username &&
      !url.password &&
      (!url.port || url.port === "443")
      ? link
      : null;
  } catch {
    return null;
  }
}
export function AccountSignin({
  cli,
  account,
  accounts,
  resume,
  claudePasteEnabled = true,
  onClose,
  onDone,
}: Props) {
  const { client, status } = useStudio();
  const { locale } = useLocale();
  const m = locale === "vi" ? vi : en;
  const [session, setSession] = useState<SigninView | null>(resume ?? null);
  const [method, setMethod] = useState<"device" | "browser" | "paste">(() => {
    const initial = defaultMethod(cli, window.location.hostname);
    return initial === "paste" && !claudePasteEnabled ? "browser" : initial;
  });
  const [label, setLabel] = useState(resume?.label ?? account?.label ?? "");
  const [terms, setTerms] = useState(false);
  const [code, setCode] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [readFailed, setReadFailed] = useState(false);
  const [retry, setRetry] = useState<(() => void) | null>(null);
  const heading = useRef<HTMLHeadingElement>(null);
  const active = useRef(true);
  const reading = useRef<Promise<SigninView> | null>(null);
  const generation = useRef(0);
  const state = session?.state ?? "name";
  const offline = status === "offline" || !client;
  const kind = cli === "claude" ? "claude_login" : "chatgpt";
  const needsTerms = !account && accounts.some((a) => a.kind === kind);
  const duplicate = accounts.some(
    (a) => a.id !== account?.id && a.label.trim().toLocaleLowerCase() === label.trim().toLocaleLowerCase(),
  );
  useEffect(() => {
    heading.current?.focus();
  }, [state]);
  useEffect(() => {
    active.current = true;
    return () => {
      active.current = false;
    };
  }, []);
  const read = useCallback(
    (id: string) => {
      if (!reading.current) {
        const pending = client!.signin(id);
        reading.current = pending;
        void pending.then(
          () => {
            if (reading.current === pending) reading.current = null;
          },
          () => {
            if (reading.current === pending) reading.current = null;
          },
        );
      }
      return reading.current;
    },
    [client],
  );
  useEffect(() => {
    if (!client || !session || !isOpen(session)) return;
    let live = true;
    let timer: ReturnType<typeof setTimeout>;
    const poll = async () => {
      try {
        const version = generation.current;
        const value = await read(session.id);
        if (live && generation.current === version) {
          setSession(value);
          setReadFailed(false);
        }
      } catch {
        if (live) setReadFailed(true);
      }
      if (live) timer = setTimeout(poll, 2000);
    };
    timer = setTimeout(poll, 2000);
    return () => {
      live = false;
      clearTimeout(timer);
    };
  }, [client, session, read]);
  async function reload() {
    if (!client || !session) return;
    try {
      const value = await read(session.id);
      if (active.current) setSession(value);
    } catch {
      if (active.current) setReadFailed(true);
    }
  }
  async function run(
    action: (key: string) => Promise<AccountResult<SigninView>>,
    key = crypto.randomUUID(),
    retryable = true,
  ) {
    setBusy(true);
    setError(null);
    setRetry(null);
    try {
      const result = await action(key);
      if (!active.current) return;
      if (result.kind === "recorded") {
        generation.current++;
        setSession(result.value);
      } else if (result.kind === "stale") await reload();
      else if (result.kind === "refused") setError(result.code);
      else {
        setError("uncertain");
        if (retryable)
          setRetry(() => () => {
            void run(action, key);
          });
      }
    } catch {
      if (active.current) {
        setError("uncertain");
        if (retryable)
          setRetry(() => () => {
            void run(action, key);
          });
      }
    } finally {
      if (active.current) setBusy(false);
    }
  }
  function close() {
    setCode("");
    onClose();
  }
  const link = session ? safeLink(session.link, cli, session.method) : null;
  const message = (value: string) => (value in m ? m[value as keyof typeof m] : `${m.unknown} ${value}`);
  const name = cli === "claude" ? "Claude" : "ChatGPT";
  const title = account
    ? locale === "vi"
      ? `Đăng nhập lại: ${account.label}`
      : `Sign in again: ${account.label}`
    : locale === "vi"
      ? `Đăng nhập ${name}`
      : `Sign in with ${name}`;
  return (
    <Dialog
      open
      onOpenChange={(open) => {
        if (!open) close();
      }}
    >
      <DialogContent aria-describedby={undefined}>
        <DialogTitle ref={heading} tabIndex={-1}>
          {state === "name" ? title : m[state]}
        </DialogTitle>
        <div aria-live="polite" className="sr-only">
          {state === "name" ? title : m[state]}
        </div>
        {state === "name" && (
          <div className="space-y-4">
            <label className="block">
              {m.name}
              <Input
                value={label}
                readOnly={!!account}
                maxLength={40}
                onChange={(e) => setLabel(e.target.value)}
              />
            </label>
            <p>{m.hint}</p>
            <fieldset className="space-y-2">
              <legend>{m.method}</legend>
              <RadioCard
                name="signin-method"
                checked={method === "browser"}
                onChange={() => setMethod("browser")}
              >
                {m.browser}
                <small className="block">{m.browserHint}</small>
              </RadioCard>
              {cli === "codex" ? (
                <RadioCard
                  name="signin-method"
                  checked={method === "device"}
                  onChange={() => setMethod("device")}
                >
                  {m.deviceMethod}
                  <small className="block">{m.deviceHint}</small>
                </RadioCard>
              ) : (
                claudePasteEnabled && (
                  <RadioCard
                    name="signin-method"
                    checked={method === "paste"}
                    onChange={() => setMethod("paste")}
                  >
                    {m.pasteMethod}
                    <small className="block">{m.pasteHint}</small>
                  </RadioCard>
                )
              )}
            </fieldset>
            {needsTerms && (
              <label className="flex gap-2">
                <Checkbox checked={terms} onChange={(e) => setTerms(e.target.checked)} />
                {m.terms}
              </label>
            )}
          </div>
        )}
        {session?.state === "starting" && <p>{m.startingDetail}</p>}
        {session?.state === "checking" && <p>{m.checkingDetail}</p>}
        {session?.state === "waiting" && (
          <div className="space-y-4">
            <p>
              {m.waitingDetail} {new Date(session.expiresAt).toLocaleString(locale)}.
            </p>
            {link && (
              <div>
                <p>{m.link}</p>
                <code className="break-all">{link}</code>
                <div>
                  <span>
                    <a href={link} target="_blank" rel="noopener noreferrer">
                      {m.open}
                    </a>
                  </span>
                  <CopyButton value={link} />
                </div>
              </div>
            )}
            {session.method === "browser" && <p>{m.browserWaiting}</p>}
            {cli === "codex" && session.deviceCode && (
              <div>
                <p>{m.device}</p>
                <strong>{session.deviceCode}</strong>
                <CopyButton value={session.deviceCode} />
              </div>
            )}
            {cli === "claude" && session.method !== "browser" && session.codeRequested && (
              <label className="block">
                {m.code}
                <Input
                  autoComplete="off"
                  aria-label={m.code}
                  value={code}
                  onChange={(e) => setCode(e.target.value)}
                  aria-invalid={session.resultCode === "code_rejected"}
                />
                <small>{session.resultCode === "code_rejected" ? m.rejected : m.codeHint}</small>
              </label>
            )}
          </div>
        )}
        {session?.state === "expired" && <p>{m.expiredDetail}</p>}
        {session?.state === "failed" && <p>{m.failedDetail}</p>}
        {session?.state === "cancelled" && <p>{m.cancelledDetail}</p>}
        {session?.resultCode &&
          !["paste_code", "code_rejected", "code_submitted", "ok", "expired", "cancelled"].includes(
            session.resultCode,
          ) && <Alert>{message(session.resultCode)}</Alert>}
        {readFailed && <p role="status">{m.trying}</p>}
        {error && (
          <Alert>
            {message(error)}{" "}
            {retry && (
              <Button disabled={offline || busy} onClick={retry}>
                {m.retry}
              </Button>
            )}
          </Alert>
        )}
        <div className="mt-4 flex justify-end gap-2">
          {state === "name" && (
            <>
              <Button variant="outline" onClick={close}>
                {m.cancel}
              </Button>
              <Button
                disabled={offline || busy || !label.trim() || duplicate || (needsTerms && !terms)}
                onClick={() => {
                  if (client)
                    void run((key) =>
                      client.startSignin(
                        {
                          cli,
                          method,
                          label: label.trim(),
                          ...(account && account.kind !== "setup_token" ? { accountId: account.id } : {}),
                        },
                        key,
                      ),
                    );
                }}
              >
                {m.start}
              </Button>
            </>
          )}
          {session && isOpen(session) && (
            <>
              <Button
                variant="outline"
                disabled={offline || busy}
                onClick={() => {
                  if (client)
                    void run((key) =>
                      client.cancelSignin(
                        { id: session.id, revision: session.revision, etag: session.etag },
                        key,
                      ),
                    );
                }}
              >
                {m.cancelSignin}
              </Button>
              {session.state === "waiting" &&
                cli === "claude" &&
                session.method !== "browser" &&
                session.codeRequested && (
                  <Button
                    disabled={offline || busy || !code.trim()}
                    onClick={() => {
                      if (!client) return;
                      const value = code;
                      setCode("");
                      void run(
                        async (key) => {
                          try {
                            return await client.sendSigninCode(
                              { id: session.id, revision: session.revision, etag: session.etag, code: value },
                              key,
                            );
                          } catch {
                            return client.sendSigninCode(
                              { id: session.id, revision: session.revision, etag: session.etag, code: value },
                              key,
                            );
                          }
                        },
                        undefined,
                        false,
                      );
                    }}
                  >
                    {m.submit}
                  </Button>
                )}
            </>
          )}
          {session &&
            !isOpen(session) &&
            (session.state === "signed_in" ? (
              <Button
                onClick={() => {
                  if (session.accountId) onDone(session.accountId);
                  close();
                }}
              >
                {m.done}
              </Button>
            ) : (
              <>
                {cli === "codex" &&
                  session.method === "device" &&
                  (session.state === "failed" || session.state === "cancelled") && (
                    <Button
                      variant="outline"
                      onClick={() => {
                        setMethod("browser");
                        setSession(null);
                        setError(null);
                        setCode("");
                        setRetry(null);
                      }}
                    >
                      {m.tryBrowser}
                    </Button>
                  )}
                <Button variant="outline" onClick={close}>
                  {m.close}
                </Button>
                <Button
                  onClick={() => {
                    setSession(null);
                    setError(null);
                    setCode("");
                    setRetry(null);
                  }}
                >
                  {m.again}
                </Button>
              </>
            ))}
        </div>
      </DialogContent>
    </Dialog>
  );
}
