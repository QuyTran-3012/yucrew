"use client";
import { useEffect, useRef, useState } from "react";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogTitle } from "@/components/ui/dialog";
import { useLocale } from "@/lib/i18n/provider";
import { useStudio } from "@/lib/studio-provider";
import type { SigninView } from "@/lib/accounts";
import type { components } from "@/generated/api";
import { AccountSignin } from "./account-signin";
import { AccountForm } from "./account-form";
import { en, vi } from "./choice-messages";
type Account = components["schemas"]["ManagedAccountView"];
type Choice = "chatgpt" | "claude" | "key" | "resume";
export function AccountAdd({
  accounts,
  claudePasteEnabled = true,
  onClose,
  onDone,
}: {
  accounts: Account[];
  claudePasteEnabled?: boolean;
  onClose(): void;
  onDone(id: string): void;
}) {
  const { locale } = useLocale();
  const m = locale === "vi" ? vi : en;
  const { client } = useStudio();
  const [choice, setChoice] = useState<Choice | null>(null);
  const [session, setSession] = useState<SigninView | null>(null);
  const [state, setState] = useState<"loading" | "ready" | "failed">("loading");
  const [retry, setRetry] = useState(0);
  const heading = useRef<HTMLHeadingElement>(null);
  useEffect(() => {
    heading.current?.focus();
  }, []);
  useEffect(() => {
    let live = true;
    if (!client) {
      return;
    }
    void client.currentSignin().then(
      (v) => {
        if (live) {
          setSession(v && ["starting", "waiting", "checking"].includes(v.state) ? v : null);
          setState("ready");
        }
      },
      () => {
        if (live) setState("failed");
      },
    );
    return () => {
      live = false;
    };
  }, [client, retry]);
  if (choice === "resume" && session)
    return (
      <AccountSignin
        cli={session.cli}
        accounts={accounts}
        claudePasteEnabled={claudePasteEnabled}
        resume={session}
        onClose={onClose}
        onDone={onDone}
      />
    );
  if (choice === "claude" || choice === "chatgpt")
    return (
      <AccountSignin
        cli={choice === "claude" ? "claude" : "codex"}
        accounts={accounts}
        claudePasteEnabled={claudePasteEnabled}
        onClose={onClose}
        onDone={onDone}
      />
    );
  if (choice)
    return <AccountForm cli="claude" mode="api_key" accounts={accounts} onClose={onClose} onDone={onDone} />;
  const items = [
    ["chatgpt", m.chatgpt, m.chatgptDesc],
    ["claude", m.claude, m.claudeDesc],
    ["key", m.key, m.keyDesc],
  ] as const;
  return (
    <Dialog
      open
      onOpenChange={(open) => {
        if (!open) onClose();
      }}
    >
      <DialogContent className="space-y-4" aria-describedby={undefined}>
        <DialogTitle className="text-xl font-semibold" ref={heading} tabIndex={-1}>
          {m.add}
        </DialogTitle>
        <div className="space-y-2">
          {state === "loading" && <p role="status">{m.checking}</p>}
          {state === "failed" && (
            <p role="alert">
              {m.failed}{" "}
              <Button
                onClick={() => {
                  setState("loading");
                  setRetry((n) => n + 1);
                }}
              >
                {m.retry}
              </Button>
            </p>
          )}
          {session && (
            <Button className="w-full justify-start" onClick={() => setChoice("resume")}>
              {m.resume}
            </Button>
          )}
          {items.map(([id, title, description]) => (
            <Button
              key={id}
              variant="outline"
              className="h-auto w-full justify-start whitespace-normal p-3 text-left"
              disabled={state !== "ready"}
              onClick={() => setChoice(id)}
            >
              <span>
                <strong>{title}</strong>
                <br />
                <small>{description}</small>
              </span>
            </Button>
          ))}
          <div className="flex justify-end">
            <Button variant="outline" onClick={onClose}>
              {m.cancel}
            </Button>
          </div>
        </div>
      </DialogContent>
    </Dialog>
  );
}
