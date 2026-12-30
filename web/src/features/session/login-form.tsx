"use client";
import { useEffect, useRef, useState } from "react";
import { createSessionClient } from "@/lib/api/session";
import { safePath } from "./safe-path";
import { navigate } from "./navigate";
import { useLocale, useT } from "@/lib/i18n/provider";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Card } from "@/components/ui/card";
import { Alert } from "@/components/ui/alert";
import Image from "next/image";

export function LoginForm() {
  const { locale, setLocale } = useLocale();
  const t = useT();
  const [announcement, setAnnouncement] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState<"invalid" | "unavailable" | null>(null);
  const [wait, setWait] = useState(0);
  const [busy, setBusy] = useState(false);
  const [local, setLocal] = useState(false);
  const field = useRef<HTMLInputElement>(null);

  useEffect(() => {
    let active = true;
    const client = createSessionClient({ origin: window.location.origin, fetch: window.fetch.bind(window) });
    const signedOut = sessionStorage.getItem("yucrew.signed-out") === "1";
    void client
      .localAvailable()
      .then(async (available) => {
        if (!active || !available) return;
        if (signedOut) {
          setLocal(true);
          return;
        }
        await client.localLogin();
        if (active) navigate(safePath(new URLSearchParams(window.location.search).get("next")));
      })
      .catch(() => {
        if (active) setLocal(false);
      });
    return () => {
      active = false;
    };
  }, []);
  async function openLocal() {
    setBusy(true);
    try {
      await createSessionClient({
        origin: window.location.origin,
        fetch: window.fetch.bind(window),
      }).localLogin();
      sessionStorage.removeItem("yucrew.signed-out");
      navigate(safePath(new URLSearchParams(window.location.search).get("next")));
    } catch {
      setLocal(false);
    } finally {
      setBusy(false);
    }
  }

  useEffect(() => {
    if (!wait) return;
    const timer = window.setTimeout(
      () =>
        setWait((n) => {
          if (n === 1) setAnnouncement(t("session.waitEnd"));
          return Math.max(0, n - 1);
        }),
      1000,
    );
    return () => window.clearTimeout(timer);
  }, [wait, t]);
  async function submit(event: React.FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError(null);
    try {
      const result = await createSessionClient({
        origin: window.location.origin,
        fetch: window.fetch.bind(window),
      }).login(password);
      setPassword("");
      if (result.kind === "ok") {
        sessionStorage.removeItem("yucrew.signed-out");
        navigate(safePath(new URLSearchParams(window.location.search).get("next")));
      } else if (result.kind === "invalid") {
        setError("invalid");
        field.current?.focus();
      } else {
        setWait(result.retryAfterSeconds);
        setAnnouncement(t("session.waitStart"));
      }
    } catch {
      setPassword("");
      setError("unavailable");
    } finally {
      setBusy(false);
    }
  }
  return (
    <main className="flex min-h-screen items-center justify-center bg-background p-6 text-foreground">
      <Card className="w-full max-w-md space-y-6">
        <div className="flex items-center justify-between">
          <div className="flex items-center gap-3">
            <Image src="/brand/yucrew-icon.svg" width={36} height={36} alt="" />
            <div>
              <div className="font-semibold">YuCrew</div>
              <div className="text-xs text-muted-foreground">{t("agentOperations")}</div>
            </div>
          </div>
          <Button
            variant="outline"
            className="h-10 min-w-10 px-2"
            aria-label={t("switchLanguage")}
            onClick={() => setLocale(locale === "en" ? "vi" : "en")}
          >
            {locale === "en" ? "VI" : "EN"}
          </Button>
        </div>
        <h1 className="text-2xl font-semibold">{t("session.signIn")}</h1>
        {local ? (
          <Button disabled={busy} onClick={() => void openLocal()}>
            {t("session.open")}
          </Button>
        ) : (
          <form onSubmit={(event) => void submit(event)} className="grid gap-4">
            <label htmlFor="password">{t("session.password")}</label>
            <Input
              ref={field}
              id="password"
              type="password"
              autoComplete="current-password"
              value={password}
              onChange={(event) => setPassword(event.target.value)}
              aria-invalid={error === "invalid"}
              aria-describedby={error === "invalid" ? "login-error" : undefined}
            />
            {error && (
              <Alert id="login-error">
                {t(error === "invalid" ? "session.invalid" : "session.unavailable")}
              </Alert>
            )}
            {wait > 0 && <p aria-hidden="true">{t("session.wait", { count: wait })}</p>}
            <span className="sr-only" role="status">
              {announcement}
            </span>
            <Button type="submit" disabled={busy || wait > 0 || !password} className="w-full">
              {t("session.signIn")}
            </Button>
          </form>
        )}
      </Card>
    </main>
  );
}
