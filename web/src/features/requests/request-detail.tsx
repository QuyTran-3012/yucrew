"use client";
import { useProjectLink } from "@/lib/use-project-link";
import Link from "next/link";
import { ArrowLeft } from "lucide-react";
import { useCallback, useRef, useState } from "react";
import { AsyncState, useWritable } from "@/components/async-state";
import { SimulatedBadge } from "@/components/simulated-badge";
import { StatusBadge } from "@/components/status-badge";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogTitle, DialogTrigger } from "@/components/ui/dialog";
import { useT } from "@/lib/i18n/provider";
import { workflowLabel } from "@/lib/registry";
import { useCommandIntent, useStudio } from "@/lib/studio-provider";
import type { CommandResult, RequestView, StudioSnapshot, Versioned } from "@/lib/studio-client";

import { QuotaBadge, QuotaWait } from "./quota-wait";
import { Dependencies } from "./dependencies";
import { FollowUps } from "./follow-ups";
import { RequestHistory } from "./request-history";
import { RequestVersions } from "./request-versions";
import { RequestTasks } from "./request-tasks";
import { RequestPlan } from "./request-plan";
import { CommandResultMessage } from "./command-result";
import type { MessageKey } from "@/lib/i18n/en";
import { agentVersionReasons } from "./agent-version-reasons";
import { LibraryRestart } from "@/features/system-design/library-restart";
import { BaseCommit } from "./base-commit";

const reasonKeys: Record<string, MessageKey> = {
  ...agentVersionReasons,
  library_revoked: "requests.reason.library_revoked",
  library_missing: "requests.reason.library_missing",
  library_stale_digest: "requests.reason.library_stale_digest",
  library_digest_mismatch: "requests.reason.library_digest_mismatch",
  library_requires: "requests.reason.library_requires",
  library_unknown_stack: "requests.reason.library_unknown_stack",
  library_template: "requests.reason.library_template",
  library_conflict: "requests.reason.library_conflict",
  library_budget: "requests.reason.library_budget",
  library_invalid: "requests.reason.library_invalid",
  library_tools_missing: "requests.reason.library_tools_missing",

  approval_invalid: "requests.reason.approval_invalid",
  base_changed: "requests.reason.base_changed",
  reconciliation_required: "requests.reason.reconciliation_required",
  input_missing: "requests.reason.input_missing",
  unsupported_stage: "requests.reason.unsupported_stage",
  artifact_invalid: "requests.reason.artifact_invalid",
  invalid_task_dependencies: "requests.reason.invalid_task_dependencies",
  manager_fixing: "requests.reason.manager_fixing",
  retry_limit: "requests.reason.retry_limit",
  template_changed: "requests.reason.template_changed",
  base_moved: "requests.reason.base_moved",
  test_fail: "requests.reason.test_fail",
  security_blocked: "requests.reason.security_blocked",
  review_changes: "requests.reason.review_changes",
  environment_missing: "requests.reason.environment_missing",
  no_test_suite: "requests.reason.no_test_suite",
  dependencies_disabled: "requests.reason.dependencies_disabled",
  lockfile_missing: "requests.reason.lockfile_missing",
  lockfile_unsupported: "requests.reason.lockfile_unsupported",
  dependencies_failed: "requests.reason.dependencies_failed",
  dependencies_too_large: "requests.reason.dependencies_too_large",
};

type Control = Versioned & { requestId: string; action: "pause" | "resume" | "cancel" | "retry" };
function Detail({ request, snapshot }: { request: RequestView; snapshot: StudioSnapshot }) {
  const t = useT();
  const { client, projectId } = useStudio();
  const writable = useWritable();
  const [pending, setPending] = useState(false);
  const [cancelOpen, setCancelOpen] = useState(false);
  const busy = useRef(false);
  const retryUnknown = useRef<(() => Promise<void>) | null>(null);
  const [canRetryUnknown, setCanRetryUnknown] = useState(false);
  const [result, setResult] = useState<
    CommandResult<{ requestId: string; revision: number }> | "unknown" | null
  >(null);
  const send = useCallback((input: Control) => (client ? client.control(input) : Promise.reject()), [client]);
  const control = useCommandIntent<Control, { requestId: string; revision: number }>(send);
  const sendAdvance = useCallback(
    (input: Versioned & { requestId: string }) => client?.simulation?.advance(input) ?? Promise.reject(),
    [client],
  );
  const advance = useCommandIntent<
    Versioned & { requestId: string },
    { requestId: string; revision: number }
  >(sendAdvance);
  const locked = pending || (result !== null && result !== "unknown" && result.kind === "pending");
  const gate = snapshot.gates.find((g) => g.requestId === request.data.request_id && g.state === "pending");
  async function run(action: Control["action"]) {
    if (!writable || busy.current || locked) return;
    busy.current = true;
    setPending(true);
    const body = {
      projectId,
      requestId: request.data.request_id,
      revision: request.revision,
      etag: request.etag,
      action,
    };
    const sendBody = async () => {
      const next = await control(body);
      setResult(next);
      if (next.kind !== "pending") {
        retryUnknown.current = null;
        setCanRetryUnknown(false);
      }
      if (action === "cancel" && next.kind === "recorded") setCancelOpen(false);
    };
    retryUnknown.current = sendBody;
    setCanRetryUnknown(true);
    try {
      await sendBody();
    } catch {
      setResult("unknown");
    } finally {
      busy.current = false;
      setPending(false);
    }
  }
  async function simulate() {
    if (!writable || busy.current || gate || (result && result !== "unknown" && result.kind === "pending"))
      return;
    busy.current = true;
    setPending(true);
    const body = {
      projectId,
      requestId: request.data.request_id,
      revision: request.revision,
      etag: request.etag,
    };
    const sendBody = async () => {
      const next = await advance(body);
      setResult(next);
      if (next.kind !== "pending") {
        retryUnknown.current = null;
        setCanRetryUnknown(false);
      }
    };
    retryUnknown.current = sendBody;
    setCanRetryUnknown(true);
    try {
      await sendBody();
    } catch {
      setResult("unknown");
    } finally {
      busy.current = false;
      setPending(false);
    }
  }
  async function follow() {
    if (!client || !result || result === "unknown" || result.kind !== "pending" || busy.current) return;
    busy.current = true;
    setPending(true);
    try {
      const next = await client.getCommandStatus(result.statusUrl);
      if (next.kind !== "recorded") setResult(next);
      else if ("requestId" in next.value) setResult({ kind: "recorded", value: next.value });
    } catch {
      setResult("unknown");
    } finally {
      busy.current = false;
      setPending(false);
    }
  }
  return (
    <div className="space-y-6">
      <LibraryRestart request={request} />
      <header className="pr-shell-controls space-y-2">
        <Link
          className="inline-flex items-center gap-1 text-sm text-muted-foreground no-underline hover:text-link"
          href="/requests"
        >
          <ArrowLeft size={16} aria-hidden="true" />
          {t("requests.back")}
        </Link>
        <h1 className="text-2xl font-semibold break-words">
          {request.data.key} · {request.title}
        </h1>
        <div className="flex flex-wrap items-center gap-3 text-sm text-muted-foreground">
          <StatusBadge code={request.data.status} live={writable} />
          {request.quotaWait && <QuotaBadge />}
          <span>{workflowLabel(request.workflow)}</span>
          <span>
            {t("requests.revision")} {request.revision}
          </span>
        </div>
        {request.blockedReason && (
          <p>
            {t(
              Object.hasOwn(reasonKeys, request.blockedReason)
                ? reasonKeys[request.blockedReason]
                : "requests.reason.unknown",
            )}
          </p>
        )}
        {request.waitingForBase && <p>{t("requests.waitingForBase")}</p>}
        <BaseCommit request={request} />
        {request.draft && <p>{t("requests.draftInfo")}</p>}
      </header>
      {request.quotaWait && (
        <QuotaWait key={`${request.data.request_id}:${request.quotaWait.nextTryAt}`} request={request} />
      )}
      <section className="rounded-xl border border-border bg-card p-4">
        <div className="flex flex-wrap items-center gap-3">
          {(client?.simulation || snapshot.simulated) && <SimulatedBadge />}
          {request.draft || request.data.status === "paused" ? (
            <Button disabled={!writable || locked} onClick={() => void run("resume")}>
              {request.draft ? t("requests.submitDraft") : t("requests.resume")}
            </Button>
          ) : (
            request.data.status !== "merged" &&
            request.data.status !== "cancelled" && (
              <Button variant="outline" disabled={!writable || locked} onClick={() => void run("pause")}>
                {t("requests.pause")}
              </Button>
            )
          )}
          {(request.data.status === "failed" || request.data.status === "blocked") &&
            !snapshot.tasks.some(
              (task) => task.data.request_id === request.data.request_id && task.data.status === "failed",
            ) && (
              <Button disabled={!writable || locked} onClick={() => void run("retry")}>
                {t("requests.retry")}
              </Button>
            )}
          {request.data.status !== "merged" && request.data.status !== "cancelled" && (
            <Dialog open={cancelOpen} onOpenChange={setCancelOpen}>
              <DialogTrigger asChild>
                <Button
                  variant="outline"
                  className="border-danger text-danger"
                  disabled={!writable || locked}
                >
                  {t("requests.cancelRequest")}
                </Button>
              </DialogTrigger>
              <DialogContent>
                <DialogTitle>
                  {t("requests.cancelRequest")} · {request.data.key} · {request.title}
                </DialogTitle>
                <DialogDescription>{t("requests.cancelWarning")}</DialogDescription>
                <div className="mt-4 flex gap-2">
                  <Button
                    variant="destructive"
                    disabled={!writable || locked}
                    onClick={() => void run("cancel")}
                  >
                    {t("requests.confirmCancel")}
                  </Button>
                  <Button variant="outline" onClick={() => setCancelOpen(false)}>
                    {t("requests.close")}
                  </Button>
                </div>
              </DialogContent>
            </Dialog>
          )}
          {client?.simulation &&
            !request.draft &&
            request.data.status !== "merged" &&
            request.data.status !== "cancelled" &&
            request.data.status !== "paused" && (
              <>
                <Button
                  className="order-first aria-disabled:opacity-50"
                  aria-disabled={
                    !writable ||
                    pending ||
                    !!gate ||
                    (result !== null && result !== "unknown" && result.kind === "pending")
                  }
                  onClick={() => void simulate()}
                >
                  {t("requests.simulate")}
                </Button>
              </>
            )}
          {gate && (
            <>
              <span className="text-warning">{t("runs.block.waiting_on_gate")}</span>
              <Link className="text-link underline" href={`/approvals/${encodeURIComponent(gate.gateRunId)}`}>
                {t("requests.approval")}
              </Link>
            </>
          )}
          <Link className="text-link underline" href={`/runs/${encodeURIComponent(request.data.key)}`}>
            {t("requests.trace")}
          </Link>
        </div>
        <CommandResultMessage result={result} pending={pending} follow={() => void follow()} />
        {result === "unknown" && canRetryUnknown && (
          <Button
            variant="outline"
            disabled={!writable || pending}
            onClick={() => {
              if (busy.current || !retryUnknown.current) return;
              busy.current = true;
              setPending(true);
              void retryUnknown
                .current()
                .catch(() => setResult("unknown"))
                .finally(() => {
                  busy.current = false;
                  setPending(false);
                });
            }}
          >
            {t("requests.checkAgain")}
          </Button>
        )}
      </section>
      <div className="grid min-w-0 items-start gap-6 min-[1200px]:grid-cols-[minmax(560px,1.65fr)_minmax(320px,1fr)]">
        <div className="space-y-6">
          <Dependencies
            projectId={projectId}
            requestId={request.data.request_id}
            etag={request.etag}
            requests={snapshot.requests}
          />
          <FollowUps projectId={projectId} requestId={request.data.request_id} etag={request.etag} />
          <RequestPlan request={request} snapshot={snapshot} />
          <RequestTasks request={request} snapshot={snapshot} />
        </div>
        <aside className="space-y-6">
          <RequestVersions request={request} snapshot={snapshot} />
          <RequestHistory request={request} snapshot={snapshot} />
        </aside>
      </div>
    </div>
  );
}
export function RequestDetail({ requestKey }: { requestKey: string }) {
  useProjectLink();
  const { snapshot, status, refresh, lastSyncedAt } = useStudio();
  const t = useT();
  const request = snapshot?.requests.find((r) => r.data.key === requestKey);
  return (
    <AsyncState status={status} onRetry={() => void refresh()} lastSyncedAt={lastSyncedAt}>
      {snapshot &&
        (request ? (
          <Detail request={request} snapshot={snapshot} />
        ) : (
          <div>
            <h1 className="text-2xl">{t("requests.notFound")}</h1>
            <Link href="/requests" className="text-link underline">
              {t("requests.back")}
            </Link>
          </div>
        ))}
    </AsyncState>
  );
}
