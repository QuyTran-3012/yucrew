"use client";
import { useProjectLink } from "@/lib/use-project-link";
import Link from "next/link";
import { ArrowLeft } from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";
import { PageTabs } from "@/components/page-tabs";
import { AsyncState, useWritable } from "@/components/async-state";
import { useAnnounce } from "@/components/live-region";
import { SimulatedBadge } from "@/components/simulated-badge";
import { StatusBadge } from "@/components/status-badge";
import { TokenMeter } from "@/components/token-meter";
import { Button } from "@/components/ui/button";
import { formatTokens } from "@/lib/format";
import { useLocale, useT } from "@/lib/i18n/provider";
import { registry, stageLabel } from "@/lib/registry";
import { useCommandIntent, useStudio } from "@/lib/studio-provider";
import type { CommandResult, RequestView, StudioSnapshot, Versioned } from "@/lib/studio-client";
import { AttemptDetail } from "./attempt-detail";
import { requestUsage, stepProgress } from "./usage";
import { RaiseLimit } from "@/features/usage/raise-limit";
import { useRequestBudget } from "@/features/usage/use-request-budget";
import { Timeline } from "./timeline";
import { QuestionCard } from "./question-card";
import { ManagerWorkPanel } from "./manager-work";
import { attemptHref, attemptReference, stageAnchor, stageHref } from "./trace-route";
import type { ManagerWork } from "@/lib/manager-work";
import { TestReport } from "./test-report";
import { DeliveryCard } from "./delivery-card";
import { DesignReviewView } from "@/features/system-design/design-review";
import { SkillsDropped } from "@/features/system-design/skills-dropped";
import { agentVersionReasons } from "@/features/requests/agent-version-reasons";

type Advance = Versioned & { requestId: string };
type Result =
  | CommandResult<{ requestId: string; revision: number } | { key: string } | { decisionId: string }>
  | "unknown"
  | null;
function Trace({ request, snapshot }: { request: RequestView; snapshot: StudioSnapshot }) {
  const t = useT();
  const { locale } = useLocale();
  const { client, projectId } = useStudio();
  const writable = useWritable();
  const announce = useAnnounce();
  const [manager, setManager] = useState<{
    projectId: string;
    requestId: string;
    work: ManagerWork | null;
  } | null>(null);
  const [managerError, setManagerError] = useState<{ projectId: string; requestId: string } | null>(null);
  const [managerRetry, setManagerRetry] = useState(0);
  useEffect(() => {
    let active = true;
    const requestId = request.data.request_id;
    if (client)
      void client.managerWork({ projectId, requestId }).then(
        (work) => {
          if (active) {
            setManager({ projectId, requestId, work });
            setManagerError(null);
          }
        },
        () => {
          if (active) setManagerError({ projectId, requestId });
        },
      );
    return () => {
      active = false;
    };
  }, [client, projectId, request.data.request_id, snapshot, managerRetry]);
  const work =
    manager?.projectId === projectId && manager.requestId === request.data.request_id ? manager.work : null;
  async function refreshQuestion() {
    if (!client) return null;
    const updated = await client.managerWork({ projectId, requestId: request.data.request_id });
    setManager({ projectId, requestId: request.data.request_id, work: updated });
    return updated?.question ?? null;
  }
  const [deliveryFailed, setDeliveryFailed] = useState(false);
  const [testsFailed, setTestsFailed] = useState(false);
  const [questionInImpact, setQuestionInImpact] = useState(false);
  const [tabRequest, setTabRequest] = useState<{ tab: string; serial: number }>();
  const [stageRequest, setStageRequest] = useState<{ taskKey: string | null; serial: number }>();
  const [selected, setSelected] = useState<string | null>(null);
  const [result, setResult] = useState<Result>(null);
  const [pending, setPending] = useState(false);
  const [message, setMessage] = useState("");
  const headingRef = useRef<HTMLHeadingElement>(null);
  const bodyRef = useRef<Omit<Advance, "idempotencyKey"> | null>(null);
  useEffect(() => {
    const read = () => {
      const params = new URLSearchParams(window.location.search);
      setSelected(params.get("attemptId") ?? params.get("attempt"));
    };
    read();
    window.addEventListener("popstate", read);
    return () => window.removeEventListener("popstate", read);
  }, []);
  const send = useCallback(
    (input: Advance) => client?.simulation?.advance(input) ?? Promise.reject(),
    [client],
  );
  const advance = useCommandIntent<Advance, { requestId: string; revision: number }>(send);
  const gate = snapshot.gates.find((g) => g.requestId === request.data.request_id && g.state === "pending");
  const finished = request.data.status === "merged" || request.data.status === "cancelled";
  const tasks = snapshot.tasks.filter((task) => task.data.request_id === request.data.request_id);
  const rows = request.steps.map((step, index) => {
    const task = tasks.find((item) => item.data.key === step.taskKey);
    const runs = snapshot.stageRuns.filter(
      (run) =>
        run.data.request_id === request.data.request_id &&
        run.data.stage_id === step.stageId &&
        run.data.scope === step.scope &&
        (step.scope === "request" || run.data.task_id === task?.data.task_id),
    );
    const attempts = runs.flatMap((run) =>
      snapshot.attempts.filter((a) => a.data.stage_run_id === run.data.stage_run_id),
    );
    return { step, runs, attempts, index };
  });
  const references = rows.flatMap(({ step, attempts }) =>
    attempts.map((attempt, i) => ({
      attempt,
      stage: step.stageId,
      title: `${stageLabel(step.stageId, locale)} · ${step.taskKey ?? t("runs.request")} · ${t("runs.attempt")} ${i + 1}`,
      ref: attemptReference(step.stageId, step.taskKey, i + 1),
    })),
  );
  const failedAttempt = references
    .filter((item) =>
      snapshot.stageRuns.some(
        (run) => run.data.stage_run_id === item.attempt.data.stage_run_id && run.data.status === "failed",
      ),
    )
    .sort((a, b) => Date.parse(a.attempt.startedAt) - Date.parse(b.attempt.startedAt))
    .at(-1);
  const fallback =
    references.findLast((v) => v.attempt.endedAt === null) ??
    [...references].sort((a, b) => Date.parse(a.attempt.startedAt) - Date.parse(b.attempt.startedAt)).at(-1);
  const current = selected
    ? (references.find((item) => item.ref === selected || item.attempt.data.attempt_id === selected) ??
      fallback)
    : fallback;
  function select(ref: string) {
    window.history.pushState(null, "", attemptHref(window.location.href, ref));
    setSelected(ref);
    if (window.matchMedia?.("(max-width: 1199px)").matches)
      requestAnimationFrame(() => headingRef.current?.focus());
  }
  async function showResult(next: Result) {
    setResult(next);
    if (next && next !== "unknown" && next.kind !== "pending") bodyRef.current = null;
    if (next && next !== "unknown" && next.kind === "recorded") {
      try {
        const latest = await client?.snapshot(projectId);
        const r = latest?.requests.find((v) => v.data.request_id === request.data.request_id);
        const text = `${t("runs.recorded")} ${r?.currentStageId ? stageLabel(r.currentStageId, locale) : ""}`;
        setMessage(text);
        announce(text);
      } catch {
        setMessage(t("runs.recorded"));
      }
    }
  }
  async function run() {
    if (!writable || pending || gate || (result && result !== "unknown" && result.kind === "pending")) return;
    setPending(true);
    const body = bodyRef.current ?? {
      projectId,
      requestId: request.data.request_id,
      revision: request.revision,
      etag: request.etag,
    };
    bodyRef.current = body;
    try {
      await showResult(await advance(body));
    } catch {
      setResult("unknown");
    } finally {
      setPending(false);
    }
  }
  async function follow() {
    if (!client || !result || result === "unknown" || result.kind !== "pending" || pending) return;
    setPending(true);
    try {
      await showResult(await client.getCommandStatus(result.statusUrl));
    } catch {
      setResult("unknown");
    } finally {
      setPending(false);
    }
  }
  const { budget, reload } = useRequestBudget(request);
  const fund = budget?.funds.find((f) => f.scope === "request");
  const usage = fund
    ? { used: fund.spent, held: fund.held - fund.pending, awaiting: fund.pending, partial: false }
    : requestUsage(snapshot, request.data.request_id);
  const limit = fund ? fund.limit : (registry.workflows[request.workflow].budget?.max_tokens ?? null);
  const groups: (typeof rows)[] = [];
  for (const row of rows) {
    const previous = groups.at(-1);
    if (row.step.skipped && previous?.[0].step.skipped && previous[0].step.reason === row.step.reason)
      previous.push(row);
    else groups.push([row]);
  }
  const step = stepProgress(request);
  const question = work?.question ?? null;
  const designArtifact = snapshot.artifacts.findLast(
    (a) => a.data.request_id === request.data.request_id && a.content.kind === "system_design",
  );
  const design = designArtifact?.content;
  const review = snapshot.artifacts.findLast(
    (a) =>
      a.data.request_id === request.data.request_id &&
      a.content.kind === "system_design_review" &&
      a.content.value.design_digest === designArtifact?.data.sha256,
  )?.content;
  const skills = request.plans.at(-1)?.data.tasks.flatMap((task) => task.skills) ?? [];
  return (
    <div className="space-y-6">
      <header className="pr-shell-controls space-y-3">
        <Link
          className="inline-flex items-center gap-1 text-sm text-muted-foreground hover:text-foreground"
          href="/runs"
        >
          <ArrowLeft aria-hidden="true" size={16} />
          {t("runs.back")}
        </Link>
        <h1 className="text-2xl font-semibold break-words">
          {request.data.key} · {request.title}
        </h1>
      </header>
      {design?.kind === "system_design" &&
        (review?.kind === "system_design_review" || request.designReview.state === "unreviewed") && (
          <DesignReviewView
            locale={locale}
            design={design.value}
            review={review?.kind === "system_design_review" ? review.value : null}
            repairRoundExhausted={request.designReview.leftAfterRepair}
          />
        )}
      <SkillsDropped locale={locale} skills={skills} />
      {(request.data.status === "failed" || request.data.status === "blocked") && failedAttempt && (
        <p>
          <button
            className="text-link underline"
            onClick={() => {
              setTabRequest((previous) => ({ tab: "progress", serial: (previous?.serial ?? 0) + 1 }));
              select(failedAttempt.ref);
            }}
          >
            {locale === "vi" ? "Bước thất bại:" : "Failed stage:"} {stageLabel(failedAttempt.stage, locale)}
          </button>
        </p>
      )}
      <section className="rounded-xl border border-border bg-card p-5">
        <div className="flex flex-wrap items-center justify-between gap-4">
          <dl className="flex flex-wrap gap-x-8 gap-y-2 text-sm">
            <div>
              <dt className="text-muted-foreground">{t("runs.status")}</dt>
              <dd>
                <StatusBadge
                  code={question && !question.answered ? "waiting_answer" : request.data.status}
                  live={writable}
                />
              </dd>
            </div>
            <div>
              <dt className="text-muted-foreground">{t("runs.progress")}</dt>
              <dd>
                {t("runs.step")} {step.current} {t("runs.of")} {step.total}
              </dd>
            </div>
            <div>
              <dt className="text-muted-foreground">{t("runs.tasks")}</dt>
              <dd>
                {tasks.filter((task) => task.data.status === "completed").length} {t("runs.of")}{" "}
                {tasks.length}
              </dd>
            </div>
          </dl>
          {client?.simulation && (
            <div className="flex flex-wrap items-center gap-3">
              <SimulatedBadge />
              {!finished && (
                <Button
                  aria-disabled={
                    !writable ||
                    pending ||
                    !!gate ||
                    (result !== null && result !== "unknown" && result.kind === "pending")
                  }
                  className={
                    !writable ||
                    pending ||
                    gate ||
                    (result !== null && result !== "unknown" && result.kind === "pending")
                      ? "opacity-50"
                      : ""
                  }
                  onClick={() => void run()}
                >
                  {pending ? t("runs.submitting") : t("runs.advance")}
                </Button>
              )}
              {gate && (
                <Link
                  className="text-link underline"
                  href={`/approvals/${encodeURIComponent(gate.gateRunId)}`}
                >
                  {t("runs.block.waiting_on_gate")} · {t("runs.gate")}
                </Link>
              )}
            </div>
          )}
        </div>
        <div className="mt-4 max-w-xl text-sm">
          {request.waitingForBase && <p>{t("requests.waitingForBase")}</p>}
          <h2 className="text-muted-foreground">
            {t("runs.budget")} · {t("runs.request")}
          </h2>
          {usage.partial && usage.used !== null && limit !== null && <p>{t("runs.atLeast")}</p>}
          {limit === null ? (
            <p>
              {usage.partial && usage.used !== null && <>{t("runs.atLeast")} </>}
              {formatTokens(usage.used, locale)} · {t("runs.noLimit")} · {t("held")}:{" "}
              {formatTokens(usage.held, locale)} · {t("awaiting")}: {formatTokens(usage.awaiting, locale)}
            </p>
          ) : (
            <>
              <TokenMeter
                used={usage.used}
                limit={limit}
                held={usage.held}
                awaiting={usage.awaiting}
                scope={t("runs.request")}
              />
              {usage.used === null && (
                <p>
                  {t("held")}: {formatTokens(usage.held, locale)} · {t("awaiting")}:{" "}
                  {formatTokens(usage.awaiting, locale)}
                </p>
              )}
            </>
          )}
        </div>
        {request.data.status === "blocked" &&
          (request.blockedReason === "budget" || request.blockedReason === "budget_time") && (
            <RaiseLimit request={request} budget={budget} reload={reload} />
          )}
        {(request.data.status === "failed" || request.data.status === "blocked") && (
          <Link
            className="mt-3 inline-block text-link underline"
            href={`/requests/${encodeURIComponent(request.data.key)}`}
          >
            {locale === "vi" ? "Mở yêu cầu để thử lại" : "Open the request to retry it"}
          </Link>
        )}
        <div className="mt-2 text-sm">
          {result === "unknown" ? (
            t("runs.unknownResult")
          ) : result?.kind === "recorded" ? (
            message || t("runs.recorded")
          ) : result?.kind === "pending" ? (
            <>
              {t("runs.pending")}{" "}
              <Button variant="link" className="underline" disabled={pending} onClick={() => void follow()}>
                {t("runs.followResult")}
              </Button>
            </>
          ) : result?.kind === "blocked" ? (
            <>
              {t("runs.blocked")}: {result.reasons.map((reason) => t(`runs.block.${reason}`)).join(", ")}
            </>
          ) : result?.kind === "conflict" ? (
            t("runs.conflict")
          ) : result?.kind === "stale" ? (
            t("runs.stale")
          ) : result?.kind === "precondition_required" ? (
            t("runs.precondition")
          ) : null}
        </div>
        {request.data.status === "blocked" && request.blockedReason === "manager_fixing" && (
          <p className="mt-2 text-sm">{t("requests.reason.manager_fixing")}</p>
        )}
        {request.data.status === "blocked" &&
          request.blockedReason &&
          Object.hasOwn(agentVersionReasons, request.blockedReason) && (
            <p className="mt-2 text-sm">{t(agentVersionReasons[request.blockedReason])}</p>
          )}
      </section>
      {question && !questionInImpact && (
        <QuestionCard
          key={question.id}
          question={question}
          projectId={projectId}
          requestId={request.data.request_id}
          sendAnswer={writable ? client?.answerManagerQuestion : undefined}
          refreshQuestion={refreshQuestion}
        />
      )}
      {question && questionInImpact && (
        <Button
          variant="outline"
          className="h-auto max-w-full whitespace-normal py-2 text-left"
          onClick={() => setTabRequest((old) => ({ tab: "result", serial: (old?.serial ?? 0) + 1 }))}
        >
          {locale === "vi"
            ? "Xem câu hỏi của Manager trong phần ảnh hưởng"
            : "See the Manager's question in Impact"}
        </Button>
      )}
      {managerError?.projectId === projectId && managerError.requestId === request.data.request_id && (
        <div role="status" className="rounded-lg border border-border p-4 space-y-2">
          <p>
            {locale === "vi" ? "Không thể tải công việc của Manager." : "Could not load the Manager's work."}
          </p>
          <Button variant="outline" onClick={() => setManagerRetry((value) => value + 1)}>
            {locale === "vi" ? "Thử lại" : "Try again"}
          </Button>
        </div>
      )}
      {snapshot.events.some(
        (event) => event.type === "manager.task_split" && event.payload.requestId === request.data.request_id,
      ) && (
        <section className="rounded-xl border border-border bg-card p-5">
          <h2 className="font-semibold">{locale === "vi" ? "Hoạt động" : "Activity"}</h2>
          <ul>
            {snapshot.events
              .filter(
                (event) =>
                  event.type === "manager.task_split" && event.payload.requestId === request.data.request_id,
              )
              .map((event) => (
                <li key={event.stream_seq} className="mt-2 text-sm break-words">
                  {locale === "vi"
                    ? `Manager đã chia ${event.payload.taskKey} thành ${event.payload.pieceCount} task trong bản ${event.payload.planVersion}.`
                    : `The Manager split ${event.payload.taskKey} into ${event.payload.pieceCount} tasks in version ${event.payload.planVersion}.`}
                </li>
              ))}
          </ul>
        </section>
      )}
      <PageTabs
        request={tabRequest}
        label={locale === "vi" ? "Chi tiết run" : "Run detail"}
        tabs={[
          {
            id: "progress",
            anchors: rows.map((row) => stageAnchor(row.index)),
            label: locale === "vi" ? "Diễn tiến" : "Progress",
            content: (
              <div className="grid min-w-0 items-start gap-6 min-[1200px]:grid-cols-[minmax(560px,1.65fr)_minmax(320px,1fr)]">
                <Timeline
                  groups={groups}
                  request={request}
                  snapshot={snapshot}
                  unknownSelection={
                    !!selected &&
                    !references.some((v) => v.ref === selected || v.attempt.data.attempt_id === selected)
                  }
                  currentRef={current?.ref}
                  select={select}
                  stageRequest={stageRequest}
                  waitingTaskKey={question && !question.answered ? question.taskKey : null}
                />
                {current && (
                  <AttemptDetail
                    headingRef={headingRef}
                    attempt={current.attempt}
                    stage={current.stage}
                    title={current.title}
                    snapshot={snapshot}
                  />
                )}
              </div>
            ),
          },
          {
            id: "result",
            label: locale === "vi" ? "Kết quả" : "Result",
            attention: {
              count: deliveryFailed || testsFailed ? 1 : 0,
              label: locale === "vi" ? "mục cần xem" : "to check",
            },
            content: (
              <>
                <DeliveryCard
                  requestId={request.data.request_id}
                  revision={request.revision}
                  onAttention={setDeliveryFailed}
                />
                <TestReport
                  requestId={request.data.request_id}
                  revision={request.revision}
                  status={request.data.status}
                  onAttention={setTestsFailed}
                  questionTaskKey={question?.taskKey}
                  questionAnswered={!!question?.answered}
                  onQuestionInImpact={setQuestionInImpact}
                  question={
                    question && questionInImpact ? (
                      <QuestionCard
                        heading="h4"
                        key={question.id}
                        question={question}
                        projectId={projectId}
                        requestId={request.data.request_id}
                        sendAnswer={writable ? client?.answerManagerQuestion : undefined}
                        refreshQuestion={refreshQuestion}
                      />
                    ) : question ? (
                      true
                    ) : undefined
                  }
                />
              </>
            ),
          },
        ]}
      />
      {work && (
        <ManagerWorkPanel
          work={work}
          currentLink={(current) => {
            const reference = references.findLast(
              (item) => item.attempt.data.stage_run_id === current.runId && item.stage === current.stageId,
            );
            if (typeof window === "undefined") return null;
            if (!reference) {
              const row = rows.find(
                (item) =>
                  item.runs.some((run) => run.data.stage_run_id === current.runId) &&
                  item.step.stageId === current.stageId,
              );
              if (!row) return null;
              const href = stageHref(window.location.href, row.index);
              return {
                href,
                select: () => {
                  window.history.pushState(null, "", href);
                  setSelected(null);
                  setTabRequest((previous) => ({ tab: "progress", serial: (previous?.serial ?? 0) + 1 }));
                  setStageRequest((previous) => ({
                    taskKey: row.step.taskKey,
                    serial: (previous?.serial ?? 0) + 1,
                  }));
                  requestAnimationFrame(() => {
                    const target = document.getElementById(stageAnchor(row.index));
                    target?.focus({ preventScroll: true });
                    target?.scrollIntoView?.({ block: "start" });
                  });
                },
              };
            }
            return {
              href: attemptHref(window.location.href, reference.ref),
              select: () => {
                setTabRequest((previous) => ({ tab: "progress", serial: (previous?.serial ?? 0) + 1 }));
                select(reference.ref);
              },
            };
          }}
        />
      )}
    </div>
  );
}
export function RunDetail({ requestKey }: { requestKey: string }) {
  const { snapshot, status, refresh, lastSyncedAt } = useStudio();
  const t = useT();
  useProjectLink();
  const request = snapshot?.requests.find((r) => r.data.key === requestKey);
  return (
    <AsyncState status={status} onRetry={() => void refresh()} lastSyncedAt={lastSyncedAt}>
      {snapshot &&
        (request ? (
          <Trace request={request} snapshot={snapshot} />
        ) : (
          <div>
            <h1 className="text-2xl">{t("runs.notFound")}</h1>
            <Link className="text-link underline" href="/runs">
              {t("runs.back")}
            </Link>
          </div>
        ))}
    </AsyncState>
  );
}
