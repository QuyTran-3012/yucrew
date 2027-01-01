"use client";
import type { RefObject } from "react";
import { ChevronRight, FileText } from "lucide-react";
import { routeReason } from "@/lib/route-codes";
import { useStudio } from "@/lib/studio-provider";
import { TokenMeter } from "@/components/token-meter";
import { formatDateTime, formatDuration, formatTokens } from "@/lib/format";
import { useLocale, useT } from "@/lib/i18n/provider";
import type { AttemptView, StudioSnapshot } from "@/lib/studio-client";
import { stageDefinition } from "@/lib/registry";
import { ContextTrace } from "./context-trace";
import { ArtifactContent } from "./artifact-content";
import { ErrorDescription } from "./error-description";
import { summarizeUsage } from "./usage";

const TEXT_KINDS = [
  "requirements",
  "plan_md",
  "design_spec",
  "diff",
  "patch",
  "unfinished_diff",
  "lessons",
  "screenshots",
] as const;
const textKind = (kind: string) => TEXT_KINDS.find((known) => known === kind);

export function AttemptDetail({
  attempt,
  stage,
  snapshot,
  headingRef,
  title,
}: {
  attempt: AttemptView;
  stage: string;
  snapshot: StudioSnapshot;
  headingRef: RefObject<HTMLHeadingElement | null>;
  title: string;
}) {
  const t = useT();
  const { client, projectId } = useStudio();
  const { locale } = useLocale();
  const missing = t("noData");
  const sum = (key: "input_total" | "cache_read" | "cache_write" | "output_total") => {
    if (!attempt.usage?.length || attempt.usage.some((u) => u[key] == null)) return null;
    return attempt.usage.reduce((total, u) => total + (u[key] ?? 0), 0);
  };
  const input = sum("input_total"),
    output = sum("output_total");
  const total = summarizeUsage([attempt.usage]);
  const artifactList = (ids: string[]) => {
    const items = snapshot.artifacts.filter((item) => ids.includes(item.data.id));
    return items.length ? (
      <ul className="divide-y divide-border">
        {items.map((item) => (
          <li key={item.data.id}>
            <details>
              <summary className="flex cursor-pointer list-none items-center gap-2 py-3 font-semibold">
                <FileText size={18} className="text-info" aria-hidden="true" />
                <span className="min-w-0 flex-1">
                  {item.content.kind === "text" && textKind(item.data.kind)
                    ? t(`runs.text.${textKind(item.data.kind)!}`)
                    : t(`runs.kind.${item.content.kind}`)}
                </span>
                <ChevronRight size={16} aria-hidden="true" />
              </summary>
              <div className="space-y-2 wrap-anywhere rounded bg-sunken p-3">
                <ArtifactContent
                  content={item.content}
                  artifactKind={item.data.kind}
                  artifactId={item.data.id}
                  client={client}
                  projectId={projectId}
                  requestId={item.data.request_id}
                />
              </div>
            </details>
          </li>
        ))}
      </ul>
    ) : (
      <p>{t("runs.noArtifacts")}</p>
    );
  };
  // Không nằm trong outputArtifactIds: đây là phần dở của lượt bị ngắt, không phải kết quả của bước.
  const unfinished = snapshot.artifacts
    .filter(
      (item) => item.data.kind === "unfinished_diff" && item.data.attempt_id === attempt.data.attempt_id,
    )
    .map((item) => item.data.id);
  const reused = snapshot.events.some(
    (event) =>
      event.project_id === snapshot.projectId &&
      event.type === "stage.succeeded" &&
      event.payload.attemptId === attempt.data.attempt_id &&
      event.payload.reused === true,
  );
  const usesModel = stageDefinition(stage).kind === "llm" && !reused;
  const zone = Intl.DateTimeFormat().resolvedOptions().timeZone;
  const run = snapshot.stageRuns.find((v) => v.data.stage_run_id === attempt.data.stage_run_id);
  const request = snapshot.requests.find((item) => item.data.request_id === run?.data.request_id);
  const latestFailedRun = snapshot.stageRuns
    .filter(
      (item) =>
        item.data.request_id === run?.data.request_id &&
        item.data.stage_id === run?.data.stage_id &&
        item.data.status === "failed",
    )
    .at(-1);
  const latestAttempt = snapshot.attempts
    .filter((item) => item.data.stage_run_id === run?.data.stage_run_id)
    .sort((a, b) => b.data.generation - a.data.generation)[0];
  const noTestSuite =
    snapshot.events.some(
      (event) =>
        event.project_id === snapshot.projectId &&
        event.type === "stage.failed" &&
        event.payload.attemptId === attempt.data.attempt_id &&
        event.payload.detail === "no_test_suite",
    ) ||
    (request?.data.status === "blocked" &&
      request.blockedReason === "no_test_suite" &&
      request.currentStageId === run?.data.stage_id &&
      latestFailedRun?.data.stage_run_id === run?.data.stage_run_id &&
      latestAttempt?.data.attempt_id === attempt.data.attempt_id);
  const packageCodes = [
    "package_undeclared",
    "manifest_invalid",
    "manifest_limit",
    "package_known",
    "package_existing",
    "package_duplicate",
  ] as const;
  const failedEvent = snapshot.events.find(
    (event) =>
      event.project_id === snapshot.projectId &&
      event.type === "stage.failed" &&
      event.payload.attemptId === attempt.data.attempt_id,
  );
  const cause = failedEvent?.payload.cause;
  const causeData: Record<string, unknown> | null =
    cause && typeof cause === "object" && !Array.isArray(cause) ? (cause as Record<string, unknown>) : null;
  const packageCode = packageCodes.find((code) => code === causeData?.code);
  const packageItems = Array.isArray(causeData?.items)
    ? causeData.items.filter((item): item is string => typeof item === "string")
    : [];
  const task = snapshot.tasks.find((v) => v.data.task_id === run?.data.task_id);
  const stageAttempts = snapshot.attempts
    .filter((item) => item.data.stage_run_id === attempt.data.stage_run_id)
    .sort((left, right) => left.data.generation - right.data.generation);
  const position = stageAttempts.findIndex((item) => item.data.attempt_id === attempt.data.attempt_id);
  const previous = position > 0 ? stageAttempts[position - 1] : undefined;
  const next = position >= 0 ? stageAttempts[position + 1] : undefined;
  const switchMessage =
    previous?.data.error_kind === "quota" &&
    previous.data.cli &&
    attempt.data.cli &&
    previous.data.cli !== attempt.data.cli
      ? t("runs.switch.from", { from: previous.data.cli, to: attempt.data.cli })
      : attempt.data.error_kind === "quota" && next?.data.cli && attempt.data.cli !== next.data.cli
        ? t("runs.switch.next", { to: next.data.cli })
        : null;
  const refusalMessage = attempt.switchRefused
    ? t(
        `runs.switchRefused.${
          [
            "already_switched",
            "not_configured",
            "not_enabled",
            "not_approved",
            "previous_run_alive",
            "retry_limit",
          ].includes(attempt.switchRefused)
            ? attempt.switchRefused
            : "unknown"
        }` as "runs.switchRefused.unknown",
      )
    : null;
  return (
    <aside
      aria-label={title}
      className="min-w-0 self-start rounded-xl border border-border bg-card p-5 text-sm min-[1200px]:sticky min-[1200px]:top-4 min-[1200px]:max-h-[calc(100vh-2rem)] min-[1200px]:overflow-y-auto"
    >
      <div className="space-y-5">
        <h2 ref={headingRef} tabIndex={-1} className="text-base font-semibold">
          {t("runs.details")}
        </h2>
        <p className="font-medium">{title}</p>
        {reused && <p>{locale === "vi" ? "Dùng lại, không gọi model" : "Reused, no model call"}</p>}
        {switchMessage && <p>{switchMessage}</p>}
        {refusalMessage && <p>{refusalMessage}</p>}
        <p>
          {t("runs.started")}: {formatDateTime(attempt.startedAt, locale, zone)}
          <br />
          {t("runs.ended")}: {formatDateTime(attempt.endedAt, locale, zone)}
        </p>
        <section>
          <h3 className="font-semibold">{t("runs.input")}</h3>
          {artifactList(attempt.inputArtifactIds.filter((id) => !attempt.outputArtifactIds.includes(id)))}
        </section>
        <section>
          <h3 className="font-semibold">{t("runs.output")}</h3>
          {artifactList(attempt.outputArtifactIds)}
        </section>
        {unfinished.length > 0 && (
          <section>
            <h3 className="font-semibold">{t("runs.unfinished")}</h3>
            <p>{t("runs.unfinishedHint")}</p>
            {artifactList(unfinished)}
          </section>
        )}
        <section>
          <h3 className="font-semibold">{t("runs.checkpoint")}</h3>
          {attempt.checkpoint ? (
            <p>
              {attempt.checkpoint.kind} · {task?.data.key ?? t("runs.request")} · {missing}
            </p>
          ) : (
            <p>{missing}</p>
          )}
        </section>
        <section>
          <h3 className="font-semibold">{t("runs.commands")}</h3>
          {attempt.commands.length ? (
            <ul className="space-y-3 rounded-[10px] border border-border bg-sunken p-3 font-mono text-xs">
              {attempt.commands.map((command, i) => (
                <li key={i}>
                  <pre className="whitespace-pre-wrap [overflow-wrap:anywhere]">{command.command}</pre>
                  <p className="mt-1 text-muted-foreground">
                    {t("runs.exit")}: {command.exitCode ?? missing} · {t("runs.duration")}:{" "}
                    {formatDuration(
                      command.durationSeconds === null ? null : command.durationSeconds * 1000,
                      locale,
                    )}
                  </p>
                  <div role="region" tabIndex={0} aria-label={t("runs.tail")} className="mt-1 overflow-auto">
                    <pre className="whitespace-pre-wrap break-all">{command.result ?? missing}</pre>
                  </div>
                </li>
              ))}
            </ul>
          ) : (
            <p>{t("runs.noCommands")}</p>
          )}
        </section>
        {attempt.data.error_kind && (
          <section>
            <h3 className="font-semibold">{t("runs.error")}</h3>
            {packageCode ? (
              <>
                <p>{t(`runs.package.${packageCode}`)}</p>
                {packageItems.map((item, index) => (
                  <p key={index}>{item}</p>
                ))}
              </>
            ) : attempt.data.error_kind === "environment_missing" && noTestSuite ? (
              <p>{t("requests.reason.no_test_suite")}</p>
            ) : (
              <ErrorDescription kind={attempt.data.error_kind} />
            )}
          </section>
        )}
        {stageDefinition(stage).kind === "deterministic" ? (
          <p>{t("runs.worker")}</p>
        ) : (
          <p>
            {t("runs.model")}: {attempt.data.model ?? missing} · {t("runs.cli")}:{" "}
            {attempt.data.cli ?? missing}
            {attempt.data.effort && ` · ${t(`runs.effort.${attempt.data.effort}`)}`}
            {attempt.accountLabel && (
              <>
                {" "}
                · {t("runs.account")}: {attempt.accountLabel}
              </>
            )}
          </p>
        )}
        {attempt.route && (
          <div className="text-xs text-muted-foreground">
            <p>{routeReason(attempt.route.reason, locale)}</p>
            {attempt.route.skipped.length > 0 && (
              <p>
                {t("runs.skipped")}{" "}
                {attempt.route.skipped
                  .map(
                    (item) =>
                      `${item.accountLabel ?? (item.cli === "claude" ? "Claude" : "Codex")}: ${routeReason(item.code, locale)}`,
                  )
                  .join("; ")}
              </p>
            )}
          </div>
        )}
        {usesModel && (
          <>
            <section>
              <h3 className="font-semibold">{t("runs.usage")}</h3>
              <dl>
                {(
                  [
                    ["runs.inputTokens", input],
                    ["runs.cacheRead", sum("cache_read")],
                    ["runs.cacheWrite", sum("cache_write")],
                    ["runs.outputTokens", output],
                  ] as const
                ).map(([label, value]) => (
                  <div className="flex justify-between gap-3" key={label}>
                    <dt>{t(label)}</dt>
                    <dd>{formatTokens(value, locale)}</dd>
                  </div>
                ))}
              </dl>
            </section>
            <section>
              <h3 className="font-semibold">{t("runs.budget")}</h3>
              {total.partial && total.used !== null && <p>{t("runs.atLeast")}</p>}
              <TokenMeter
                used={total.used}
                limit={attempt.budget?.max_tokens ?? null}
                held={attempt.reservedTokens}
                awaiting={attempt.pendingTokens}
                scope={t("runs.attempt")}
              />
              {(total.used === null || attempt.budget?.max_tokens == null) && (
                <p>
                  {t("held")}: {formatTokens(attempt.reservedTokens, locale)} · {t("awaiting")}:{" "}
                  {formatTokens(attempt.pendingTokens, locale)}
                </p>
              )}
            </section>
          </>
        )}
        {stageDefinition(stage).kind === "deterministic" ? (
          <p>{locale === "vi" ? "Giai đoạn này không dùng AI." : "This stage does not use AI."}</p>
        ) : (
          <ContextTrace
            runId={attempt.data.stage_run_id}
            number={attempt.data.generation}
            revision={attempt.revision}
            status={run?.data.status}
          />
        )}
      </div>
    </aside>
  );
}
