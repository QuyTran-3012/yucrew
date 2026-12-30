"use client";
import { useRef, useState } from "react";
import { RadioCard } from "@/components/radio-card";
import { Card } from "@/components/ui/card";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { repositoryMessages } from "./messages";
import { Badge } from "@/components/ui/badge";
import { Input } from "@/components/ui/input";
import { useLocale } from "@/lib/i18n/provider";
import { useStudio } from "@/lib/studio-provider";
import type { BootstrapInput, BootstrapTarget } from "@/lib/studio-client";

export function CreateRepository({
  input,
  creation,
}: {
  input: BootstrapInput;
  creation: "off" | "available";
}) {
  const { locale } = useLocale();
  const t = repositoryMessages[locale];
  const { client } = useStudio();
  const [owner, setOwner] = useState("");
  const [name, setName] = useState(
    String(input.options.project_name ?? "")
      .toLowerCase()
      .replace(/[^a-z0-9-]+/g, "-"),
  );
  const [branch, setBranch] = useState("main");
  const [visibility, setVisibility] = useState<"private" | "public">("private");
  const [checked, setChecked] = useState<BootstrapTarget | null>(null);
  const [agreed, setAgreed] = useState(false);
  const [key, setKey] = useState("");
  const [error, setError] = useState("");
  const [checking, setChecking] = useState(false);
  const [busy, setBusy] = useState(false);
  const serial = useRef(0);
  function reset() {
    serial.current++;
    setChecked(null);
    setAgreed(false);
    setError("");
  }
  async function check() {
    if (!client || checking) return;
    reset();
    setChecking(true);
    const request = serial.current;
    try {
      const result = await client.bootstrapTarget({ ...input, target: { owner, name, branch, visibility } });
      if (request !== serial.current) return;
      if (result.creation === "off") {
        setError("bootstrap_off");
        return;
      }
      setChecked(result);
      setKey(crypto.randomUUID());
    } catch (e) {
      if (request === serial.current) setError(e instanceof Error ? e.message : "unknown");
    } finally {
      setChecking(false);
    }
  }
  async function submit() {
    if (!client || !checked || busy) return;
    setBusy(true);
    setError("");
    try {
      const result = await client.agreeBootstrap(
        {
          ...input,
          target: checked.target,
          consentDigest: checked.consentDigest,
          allowedOperations: checked.operations.map((op) => op.code),
        },
        key,
      );
      const url = new URL(window.location.href);
      url.searchParams.set("intent", result.intentId);
      window.history.replaceState(null, "", url);
      window.dispatchEvent(new PopStateEvent("popstate"));
    } catch (e) {
      const code = e instanceof Error ? e.message : "unknown";
      if (code === "consent_changed" || code === "target_taken") {
        setChecked(null);
        setAgreed(false);
      }
      setError(code);
    } finally {
      setBusy(false);
    }
  }
  return (
    <Card className="space-y-4 min-w-0 break-words">
      <h2 className="text-lg font-semibold">{t.title}</h2>
      {creation === "off" ? (
        <p>{t.off}</p>
      ) : (
        <>
          <div className="grid gap-4 md:grid-cols-2">
            <label className="block">
              {t.owner}
              <Input
                className="block w-full"
                disabled={busy}
                value={owner}
                onChange={(e) => {
                  setOwner(e.target.value);
                  reset();
                }}
              />
            </label>
            <label className="block">
              {t.name}
              <Input
                className="block w-full"
                disabled={busy}
                value={name}
                onChange={(e) => {
                  setName(e.target.value);
                  reset();
                }}
              />
            </label>
          </div>
          <fieldset className="space-y-2">
            <legend>{t.visibility}</legend>
            {(["private", "public"] as const).map((v) => (
              <RadioCard
                key={v}
                name="visibility"
                disabled={busy}
                checked={visibility === v}
                onChange={() => {
                  setVisibility(v);
                  reset();
                }}
              >
                <strong>{t[v]}</strong>
                {v === "public" && <span className="block text-sm text-muted-foreground">{t.warning}</span>}
              </RadioCard>
            ))}
          </fieldset>
          <label className="block">
            {t.branch}
            <Input
              className="block w-full"
              disabled={busy}
              value={branch}
              onChange={(e) => {
                setBranch(e.target.value);
                reset();
              }}
            />
          </label>
          <Button type="button" variant="outline" disabled={busy || checking} onClick={() => void check()}>
            {checking ? t.checking : t.check}
          </Button>
          {error && (
            <p role="alert">
              {error === "invalid_request" || error === "invalid_target"
                ? t.invalid_target
                : error === "response_lost"
                  ? t.lost
                  : error === "consent_changed"
                    ? t.consent_changed
                    : error === "target_taken"
                      ? t.target_taken
                      : error === "bootstrap_off"
                        ? t.bootstrap_off
                        : t.error}
            </p>
          )}
          {checked && (
            <div className="space-y-4 rounded-md border border-border p-4">
              <dl className="grid gap-3 sm:grid-cols-3">
                <div>
                  <dt className="text-sm text-muted-foreground">{t.name}</dt>
                  <dd>
                    {checked.target.owner}/{checked.target.name}
                  </dd>
                </div>
                <div>
                  <dt className="text-sm text-muted-foreground">{t.visibility}</dt>
                  <dd>
                    <Badge>{t[checked.target.visibility]}</Badge>
                  </dd>
                </div>
                <div>
                  <dt className="text-sm text-muted-foreground">{t.branch}</dt>
                  <dd>{checked.target.branch}</dd>
                </div>
              </dl>
              {checked.target.visibility === "public" && (
                <div role="alert" className="rounded-md border border-warning p-4">
                  {t.warning}
                </div>
              )}
              <p>{t.seed}</p>
              <pre className="whitespace-pre-wrap break-all max-h-80 overflow-auto rounded-md bg-muted p-3">
                {checked.seed.text}
              </pre>
              <ol className="list-decimal space-y-1 pl-5">
                <li>{t.operation1}</li>
                <li>{t.operation2}</li>
              </ol>
              <div className="rounded-md border border-info bg-info-surface p-4">{t.promise}</div>
              <label className="flex gap-2">
                <Checkbox
                  className="mt-0.5 shrink-0"
                  disabled={busy}
                  checked={agreed}
                  onChange={(e) => setAgreed(e.target.checked)}
                />
                {t.agree} {t[checked.target.visibility].toLowerCase()} {t.repositoryWord}{" "}
                {checked.target.owner}/{checked.target.name}
              </label>
              <Button type="button" disabled={busy || !agreed} onClick={() => void submit()}>
                {t.create}
              </Button>
            </div>
          )}
        </>
      )}
    </Card>
  );
}
