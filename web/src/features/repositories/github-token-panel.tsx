"use client";

import { useCallback, useEffect, useId, useRef, useState } from "react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { useWritable } from "@/components/async-state";
import { useLocale } from "@/lib/i18n/provider";
import { useStudio } from "@/lib/studio-provider";
import type { GitHubTokenStatus } from "@/lib/github-token";
import { GitHubTokenForm, type TokenInput } from "./github-token-form";

export function GitHubTokenPanel({
  projectId,
  repositoryUrl,
  profileRef,
  onSaved,
  onStatusChange,
}: {
  projectId: string;
  repositoryUrl: string;
  profileRef?: string;
  onSaved?: (ref: string) => void;
  onStatusChange?: (status: GitHubTokenStatus) => void;
}) {
  const { client } = useStudio();
  const { locale } = useLocale();
  const writable = useWritable();
  const id = useId();
  const [name, setName] = useState("default");
  const ref = profileRef || name;
  const scope = JSON.stringify([projectId, ref]);
  const [loaded, setStatus] = useState<{ scope: string; value: GitHubTokenStatus } | null>(null);
  const status = loaded?.scope === scope ? loaded.value : null;
  const [unavailable, setUnavailable] = useState(false);
  const callback = useRef(onSaved);
  const statusCallback = useRef(onStatusChange);
  useEffect(() => {
    callback.current = onSaved;
  }, [onSaved]);
  useEffect(() => {
    statusCallback.current = onStatusChange;
  }, [onStatusChange]);
  const refresh = useCallback(async () => {
    if (!client || !ref) return;
    const next = await client.githubTokenStatus(projectId, ref);
    setStatus({ scope, value: next });
    statusCallback.current?.(next);
    setUnavailable(false);
    if (next.state === "saved") callback.current?.(ref);
  }, [client, projectId, ref, scope]);
  useEffect(() => {
    let live = true;
    async function read() {
      if (!client || !ref) return;
      try {
        const next = await client.githubTokenStatus(projectId, ref);
        if (live) {
          setStatus({ scope, value: next });
          statusCallback.current?.(next);
          setUnavailable(false);
        }
      } catch {
        if (live) setUnavailable(true);
      }
    }
    void read();
    return () => {
      live = false;
    };
  }, [client, projectId, ref, scope]);
  useEffect(() => {
    if (!status || !["pending", "checking", "saving"].includes(status.state ?? "")) return;
    const timer = setTimeout(() => {
      void refresh().catch(() => setUnavailable(true));
    }, 1000);
    return () => clearTimeout(timer);
  }, [status, refresh]);
  async function send(input: TokenInput) {
    if (!client || !status) throw Error("unavailable");
    try {
      await client.saveGitHubToken(
        projectId,
        { ...input, profileRef: ref, repositoryUrl, revision: status.revision },
        crypto.randomUUID(),
        status.etag,
      );
    } finally {
      await refresh();
    }
  }
  async function remove() {
    if (!client || !status) throw Error("unavailable");
    try {
      await client.removeGitHubToken(projectId, ref, status.revision, crypto.randomUUID(), status.etag);
    } finally {
      await refresh();
    }
  }
  const vi = locale === "vi";
  const noData = vi ? "Chưa có số liệu" : "No data";
  const pending = status && ["pending", "checking", "saving"].includes(status.state ?? "");
  return (
    <section
      aria-label={vi ? "Token GitHub của hồ sơ" : "Profile GitHub token"}
      className="min-w-0 space-y-3 border-t border-border pt-4 text-sm"
    >
      {!profileRef && (
        <>
          <label htmlFor={id}>{vi ? "Tên hồ sơ truy cập" : "Access profile name"}</label>
          <Input
            className="w-full min-w-0"
            id={id}
            value={name}
            onChange={(event) => setName(event.target.value)}
            autoComplete="off"
            maxLength={100}
          />
        </>
      )}
      <p>
        {status?.stored ? (vi ? "Đã lưu token" : "Token stored") : vi ? "Chưa lưu token" : "Token not stored"}
      </p>
      <p>
        {vi ? "Lưu lúc: " : "Stored at: "}
        {status?.storedAt ? new Date(status.storedAt).toLocaleString(locale) : noData}
      </p>
      <p>
        {vi ? "Kiểm gần nhất: " : "Last check: "}
        {status?.checkedAt ? new Date(status.checkedAt).toLocaleString(locale) : noData}
      </p>
      {pending && <p role="status">{vi ? "Đang xử lý token…" : "Processing token…"}</p>}
      {unavailable && (
        <Button
          type="button"
          variant="outline"
          onClick={() => void refresh().catch(() => setUnavailable(true))}
        >
          {vi ? "Tải lại trạng thái" : "Reload status"}
        </Button>
      )}
      {unavailable && (
        <p role="alert">
          {vi ? "Chưa tải được trạng thái. Hãy thử lại." : "Could not load status. Try again."}
        </p>
      )}
      <fieldset disabled={!writable || !status || !!pending || !ref || !repositoryUrl} className="min-w-0">
        <GitHubTokenForm
          key={scope}
          locale={locale}
          onSend={send}
          onRemove={remove}
          stored={status?.stored}
          result={status?.result ?? undefined}
          simulated={status?.simulated}
        />
      </fieldset>
    </section>
  );
}
