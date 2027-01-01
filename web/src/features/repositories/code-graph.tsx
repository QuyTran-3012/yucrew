"use client";
import { useCallback, useEffect, useRef, useState } from "react";
import { useWritable } from "@/components/async-state";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { Switch } from "@/components/ui/switch";
import type { MessageKey } from "@/lib/i18n/en";
import { useLocale, useT } from "@/lib/i18n/provider";
import { formatDateTime } from "@/lib/format";
import { useCommandIntent, useStudio } from "@/lib/studio-provider";
import type { RepositoryResult, RepositoryView, Versioned } from "@/lib/studio-client";
import { CommandFeedback } from "./command-result";

const errorMessages: Record<string, MessageKey> = {
  graph_missing: "repositories.map.missing",
  graph_corrupt: "repositories.map.corrupt",
  graph_timeout: "repositories.map.timeout",
  build_failed: "repositories.map.buildFailed",
  build_stopped: "repositories.map.buildStopped",
  build_interrupted: "repositories.map.interrupted",
  clone_missing: "repositories.map.cloneMissing",
  tree_building: "repositories.map.treeBuilding",
  invalid_install: "repositories.map.invalidConfig",
  invalid_identity: "repositories.map.invalidConfig",
  invalid_metadata: "repositories.map.invalid",
  invalid_commit: "repositories.map.commitMissing",
  image_unavailable: "repositories.map.imageUnavailable",
  box_unavailable: "repositories.map.boxUnavailable",
  snapshot_failed: "repositories.map.snapshotFailed",
  commit_missing: "repositories.map.commitMissing",
  cleanup_failed: "repositories.map.cleanupFailed",
  graph_invalid: "repositories.map.invalid",
  graph_too_large: "repositories.map.tooLarge",
  store_failed: "repositories.map.storeFailed",
  code_map_disabled: "repositories.map.disabledError",
};
type Input = Versioned & { repositoryId: string; enabled?: boolean };
export function CodeGraph({
  repository,
  onChange,
  name,
}: {
  repository: RepositoryView;
  onChange: () => void;
  name?: string;
}) {
  const { client } = useStudio();
  const connectionWritable = useWritable();
  const writable = connectionWritable && repository.canWrite === true;
  const t = useT();
  const { locale } = useLocale();
  const [busy, setBusy] = useState(false);
  const [unknown, setUnknown] = useState(false);
  const [result, setResult] = useState<RepositoryResult | null>(null);
  const last = useRef<Omit<Input, "idempotencyKey"> | null>(null);
  const switchRef = useRef<HTMLButtonElement>(null);
  const rebuildRef = useRef<HTMLButtonElement>(null);
  const retryRef = useRef<HTMLButtonElement>(null);
  const restoreFocus = useRef(false);
  useEffect(() => {
    if (busy || !restoreFocus.current) return;
    restoreFocus.current = false;
    const target = unknown
      ? retryRef.current
      : last.current?.enabled === undefined
        ? rebuildRef.current
        : switchRef.current;
    (target && !target.disabled ? target : switchRef.current)?.focus();
  }, [busy, unknown]);
  const send = useCallback(
    (input: Input) => {
      if (!client) throw new Error("client_unavailable");
      return client.codeMapCommand(input);
    },
    [client],
  );
  const command = useCommandIntent<Input, { repositoryId: string; operationId?: string }, RepositoryResult>(
    send,
  );
  const map = repository.codeMap;
  const enabled = map.state !== "off";
  const behind = enabled && map.behind === true;
  async function act(value?: boolean) {
    if (
      busy ||
      !writable ||
      (!unknown && ["stale", "conflict", "precondition_required"].includes(result?.kind ?? ""))
    )
      return;
    const body =
      unknown && last.current
        ? last.current
        : {
            projectId: repository.data.project_id,
            repositoryId: repository.data.repository_id,
            revision: repository.data.revision,
            etag: repository.etag,
            ...(value === undefined ? {} : { enabled: value }),
          };
    last.current = body;
    setBusy(true);
    setUnknown(false);
    setResult(null);
    try {
      setResult(await command(body));
      onChange();
    } catch {
      setUnknown(true);
    } finally {
      setBusy(false);
      restoreFocus.current = true;
    }
  }
  const built = enabled ? (map.builtAt ?? null) : null;
  const needsRefresh = ["stale", "conflict", "precondition_required"].includes(result?.kind ?? "");
  const toggle = (
    <Switch
      ref={switchRef}
      checked={enabled}
      aria-label={name ? `${t("repositories.map.use")} ${name}` : t("repositories.map.use")}
      disabled={!writable || busy || unknown || needsRefresh || repository.data.status === "archived"}
      onClick={() => void act(!enabled)}
    />
  );
  if (name)
    return (
      <div className="border-t border-border py-3">
        <div className="flex items-center justify-between gap-3">
          <div className="min-w-0">
            <p className="font-semibold break-all">{name}</p>
            <p className="text-sm text-muted-foreground">
              {map.codeFiles !== null && map.codeFiles < 30
                ? t("repositories.map.settingsSmall")
                : t("repositories.map.settingsNote")}
            </p>
          </div>
          {toggle}
        </div>
        {busy && (
          <p role="status" className="text-sm text-muted-foreground">
            {t("repositories.map.saving")}
          </p>
        )}
        {unknown && (
          <Button ref={retryRef} variant="outline" disabled={!writable || busy} onClick={() => void act()}>
            {t("repositories.retrySameKey")}
          </Button>
        )}
        <CommandFeedback
          result={result}
          unknown={unknown}
          onRefresh={() => {
            setResult(null);
            onChange();
          }}
        />
      </div>
    );
  return (
    <Card className="min-w-0 space-y-4 rounded-[14px] p-5">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h2 className="text-base font-semibold">{t("repositories.map.title")}</h2>
          <p className="text-sm text-muted-foreground">{t("repositories.map.description")}</p>
        </div>
        <span
          className={`rounded px-2 py-1 text-sm ${behind ? "bg-warning-surface text-warning" : map.state === "failed" ? "bg-danger-surface text-danger" : map.state === "ready" ? "bg-success-surface text-success" : map.state === "building" || map.state === "queued" ? "bg-info-surface text-info" : "bg-muted text-muted-foreground"}`}
        >
          {t(behind ? "repositories.map.behind" : `repositories.map.${map.state}`)}
        </span>
      </div>
      {behind && <p className="rounded bg-sunken p-3 text-sm">{t("repositories.map.behindHelp")}</p>}
      {enabled && (map.state === "failed" || map.errorCode) && (
        <div role="status" className="rounded bg-danger-surface p-3 text-sm text-danger">
          {map.state === "failed" && <p className="font-semibold">{t("repositories.map.failedHelp")}</p>}
          {map.errorCode && (
            <p>
              {Object.hasOwn(errorMessages, map.errorCode) ? t(errorMessages[map.errorCode]) : map.errorCode}
            </p>
          )}
        </div>
      )}
      {(map.state === "building" || map.state === "queued") && (
        <p className="text-sm text-muted-foreground">{t("repositories.map.buildingHelp")}</p>
      )}
      {map.state === "ready" && map.codeFiles !== null && map.codeFiles < 30 && (
        <p className="rounded bg-sunken p-3 text-sm">{t("repositories.map.small")}</p>
      )}
      <dl className="grid grid-cols-2 gap-4 text-sm sm:grid-cols-3">
        <div>
          <dt className="text-muted-foreground">{t("repositories.map.commit")}</dt>
          <dd className="font-mono break-all">
            {enabled ? (map.commit?.slice(0, 7) ?? t("noData")) : t("noData")}
          </dd>
        </div>
        <div>
          <dt className="text-muted-foreground">{t("repositories.map.built")}</dt>
          <dd>
            {built
              ? formatDateTime(built, locale, Intl.DateTimeFormat().resolvedOptions().timeZone)
              : t("noData")}
          </dd>
        </div>
        <div>
          <dt className="text-muted-foreground">{t("repositories.map.files")}</dt>
          <dd>{enabled ? (map.codeFiles ?? t("noData")) : t("noData")}</dd>
        </div>
        {enabled && map.filesLeftOut !== null && map.filesLeftOut > 0 && (
          <div>
            <dt className="text-muted-foreground">{t("repositories.map.omitted")}</dt>
            <dd>{map.filesLeftOut}</dd>
          </div>
        )}
      </dl>
      <div className="flex items-center justify-between gap-3 border-t border-border pt-4">
        <div>
          <p className="font-semibold">{t("repositories.map.use")}</p>
          <p className="text-sm text-muted-foreground">{t("repositories.map.only")}</p>
        </div>
        {toggle}
      </div>
      <div className="flex flex-wrap items-center justify-between gap-3">
        <p className="text-sm text-muted-foreground">{t("repositories.map.noWrite")}</p>
        <Button
          ref={rebuildRef}
          variant="outline"
          disabled={
            !writable ||
            busy ||
            unknown ||
            needsRefresh ||
            !enabled ||
            repository.data.status !== "ready" ||
            !repository.data.remote_sha ||
            map.state === "building" ||
            map.state === "queued"
          }
          onClick={() => void act()}
        >
          {t("repositories.map.rebuild")}
        </Button>
      </div>
      {busy && (
        <p role="status" className="text-sm text-muted-foreground">
          {t("repositories.map.saving")}
        </p>
      )}
      {unknown && (
        <Button ref={retryRef} variant="outline" disabled={!writable || busy} onClick={() => void act()}>
          {t("repositories.retrySameKey")}
        </Button>
      )}
      <CommandFeedback
        result={result}
        unknown={unknown}
        onRefresh={() => {
          setResult(null);
          onChange();
        }}
      />
    </Card>
  );
}
