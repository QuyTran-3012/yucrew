import receipts from "../../../../backend/tests/fixtures/req071/receipts.json";
import type { UsageRecord } from "@/generated/contracts";
export function req071Usage(): UsageRecord[] {
  return [
    ...new Map(
      receipts.map((r) => [JSON.stringify([r.provider, r.source_namespace, r.provider_call_id]), r]),
    ).values(),
  ];
}

import { registry } from "../registry";
import type { StudioSnapshot, UsageGroup, UsageSummary, UsageBudget } from "../studio-client";
type Row = UsageSummary["total"];
const timezone = "Asia/Ho_Chi_Minh";
const askDay = "2026-12-23";
const askKeys = {
  project: ["ask-manager", "Ask Manager"],
  cli: ["ask-manager", "Ask Manager"],
  model: ["gpt-6.1-luna", "gpt-6.1-luna"],
  provider: ["openai", "openai"],
  day: [askDay, askDay],
} as const;
const blank = (key: string | null, label: string | null): Row => ({
  key,
  label,
  calls: 0,
  missingCalls: 0,
  spent: 0,
  input: 0,
  cacheRead: 0,
  cacheWrite: 0,
  output: 0,
  failedTokens: 0,
  repairTokens: 0,
  cost: {},
  unpricedCalls: 0,
});
const add = (a: number | null, b: number | null | undefined) => (b == null ? a : (a ?? 0) + b);
const localDay = (stamp: string) =>
  new Intl.DateTimeFormat("en-CA", {
    timeZone: timezone,
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
  }).format(new Date(stamp));
type Merged = UsageSummary["merged"];
const perRequest = (merged: Omit<Merged, "perRequest">): Merged => ({
  ...merged,
  perRequest: merged.tokens === null ? null : Math.floor(merged.tokens / merged.requests),
});
/** Như API: mọi lượt gọi cả đời của các request merge trong khoảng ngày; mẫu lấy lượt cuối làm ngày merge. */
function mergedSummary(snapshot: StudioSnapshot, options: { from?: string; to?: string }): Merged {
  const merged = { requests: 0, tokens: null as number | null, missingCalls: 0 };
  for (const request of snapshot.requests.filter((item) => item.data.status === "merged")) {
    const runs = new Set(
      snapshot.stageRuns
        .filter((run) => run.data.request_id === request.data.request_id)
        .map((run) => run.data.stage_run_id),
    );
    const attempts = snapshot.attempts.filter((attempt) => runs.has(attempt.data.stage_run_id));
    const last = attempts.at(-1);
    const day = last && localDay(last.endedAt ?? last.startedAt);
    if ((options.from && (!day || day < options.from)) || (options.to && (!day || day > options.to)))
      continue;
    merged.requests++;
    for (const record of attempts.flatMap((attempt) => attempt.usage ?? [])) {
      const spent = add(record.input_total ?? null, record.output_total);
      if (spent === null) merged.missingCalls++;
      merged.tokens = add(merged.tokens, spent);
    }
  }
  return perRequest(merged);
}
export function fixtureSummary(
  snapshot: StudioSnapshot,
  options: { by: UsageGroup; from?: string; to?: string },
): UsageSummary {
  const groups = new Map<string | null, Row>();
  const total = blank(null, null);
  const failed = new WeakSet<Row>();
  const repaired = new WeakSet<Row>();
  for (const attempt of snapshot.attempts) {
    const run = snapshot.stageRuns.find((r) => r.data.stage_run_id === attempt.data.stage_run_id);
    if (!run) continue;
    const previousRuns = snapshot.stageRuns
      .slice(0, snapshot.stageRuns.indexOf(run))
      .filter(
        (r) =>
          r.data.request_id === run.data.request_id &&
          r.data.task_id === run.data.task_id &&
          r.data.stage_id === run.data.stage_id,
      ).length;
    const request = snapshot.requests.find((r) => r.data.request_id === run.data.request_id);
    const task = snapshot.tasks.find((t) => t.data.task_id === run.data.task_id);
    const records = attempt.usage?.length
      ? attempt.usage
      : attempt.endedAt && ((attempt.reservedTokens ?? 0) > 0 || (attempt.pendingTokens ?? 0) > 0)
        ? [null]
        : [];
    for (const record of records) {
      const day = localDay(record?.observed_at ?? attempt.endedAt ?? attempt.startedAt);
      if ((options.from && day < options.from) || (options.to && day > options.to)) continue;
      const [key, label] = {
        stage: [run.data.stage_id, run.data.stage_id],
        task: [task?.data.task_id ?? null, task?.title ?? null],
        request: [request?.data.request_id ?? null, request?.title ?? null],
        model: [record?.model ?? attempt.data.model, record?.model ?? attempt.data.model],
        day: [day, day],
        cli: [attempt.data.cli ?? null, attempt.data.cli ?? null],
        provider: [record?.provider ?? null, record?.provider ?? null],
        project: [null, null],
      }[options.by];
      if (!groups.has(key)) groups.set(key, blank(key, label));
      for (const row of [total, groups.get(key)!]) {
        if (row.calls === 0) {
          row.spent = row.input = row.cacheRead = row.cacheWrite = row.output = null;
        }
        row.calls++;
        row.unpricedCalls++;
        if (record?.total_status !== "complete") row.missingCalls++;
        const spent = add(record?.input_total ?? null, record?.output_total);
        row.spent = add(row.spent, spent);
        row.input = add(row.input, record?.input_total);
        row.cacheRead = add(row.cacheRead, record?.cache_read);
        row.cacheWrite = add(row.cacheWrite, record?.cache_write);
        row.output = add(row.output, record?.output_total);
        if (attempt.data.error_kind) {
          if (!failed.has(row)) row.failedTokens = null;
          failed.add(row);
          row.failedTokens = add(row.failedTokens, spent);
        }
        if (previousRuns > 0) {
          if (!repaired.has(row)) row.repairTokens = null;
          repaired.add(row);
          row.repairTokens = add(row.repairTokens, spent);
        }
      }
    }
  }
  return {
    items: [...groups.values()],
    total,
    timezone,
    merged: mergedSummary(snapshot, options),
  };
}
function mergeRows(rows: Row[], key: string | null, label: string | null): Row {
  const nullable = (
    field: "spent" | "input" | "cacheRead" | "cacheWrite" | "output" | "failedTokens" | "repairTokens",
  ) => {
    const values = rows.map((row) => row[field]).filter((value): value is number => value !== null);
    return values.length ? values.reduce((sum, value) => sum + value, 0) : null;
  };
  const cost: Record<string, string> = {};
  for (const row of rows) {
    for (const [currency, amount] of Object.entries(row.cost))
      cost[currency] = String(Number(cost[currency] ?? 0) + Number(amount));
  }
  return {
    key,
    label,
    calls: rows.reduce((sum, row) => sum + row.calls, 0),
    missingCalls: rows.reduce((sum, row) => sum + row.missingCalls, 0),
    spent: nullable("spent"),
    input: nullable("input"),
    cacheRead: nullable("cacheRead"),
    cacheWrite: nullable("cacheWrite"),
    output: nullable("output"),
    failedTokens: nullable("failedTokens"),
    repairTokens: nullable("repairTokens"),
    cost,
    unpricedCalls: rows.reduce((sum, row) => sum + row.unpricedCalls, 0),
  };
}
export function fixtureAllSummary(
  sources: { projectId: string; projectName: string; snapshot: StudioSnapshot }[],
  options: { by: UsageGroup; from?: string; to?: string },
): UsageSummary {
  if (["stage", "task", "request"].includes(options.by)) throw new Error("invalid_group"); // như API
  const summaries = sources.map(({ snapshot }) =>
    fixtureSummary(snapshot, { ...options, by: options.by === "project" ? "stage" : options.by }),
  );
  // Một lượt gọi của Ask Manager: không thuộc project nào, chỉ có ở phạm vi mọi project, như API.
  const [askKey, askLabel] = askKeys[options.by as keyof typeof askKeys];
  const inRange =
    (!options.from || askDay >= options.from) && (!options.to || askDay <= options.to) && sources.length > 0;
  const ask: Row[] = inRange
    ? [
        {
          ...blank(askKey, askLabel),
          calls: 1,
          unpricedCalls: 1,
          input: 2_100,
          output: 300,
          spent: 2_400,
        },
      ]
    : [];
  const total = mergeRows([...summaries.map((summary) => summary.total), ...ask], null, null);
  const rows =
    options.by === "project"
      ? sources.map((source, index) => ({
          ...summaries[index].total,
          key: source.projectId,
          label: source.projectName,
        }))
      : summaries.flatMap((summary) => summary.items);
  const all = [...rows, ...ask];
  const items = [...new Set(all.map((row) => row.key))].map((key) => {
    const same = all.filter((row) => row.key === key);
    return mergeRows(same, key, same[0].label);
  });
  const merged = summaries.map((summary) => summary.merged);
  return {
    items,
    total,
    timezone,
    merged: perRequest({
      requests: merged.reduce((sum, item) => sum + item.requests, 0),
      tokens: merged.reduce((sum: number | null, item) => add(sum, item.tokens), null),
      missingCalls: merged.reduce((sum, item) => sum + item.missingCalls, 0),
    }),
  };
}
// Như API: "held" gồm cả phần đang chờ đối soát. Mỗi lượt mẫu chỉ có một khoản, ghi ở một hoặc cả hai ô.
const heldTokens = (attempts: StudioSnapshot["attempts"]) =>
  attempts.reduce((n, a) => n + Math.max(a.reservedTokens ?? 0, a.pendingTokens ?? 0), 0);

export function fixtureBudget(
  snapshot: StudioSnapshot,
  requestId: string | undefined,
  now: string,
): UsageBudget {
  if (requestId && !snapshot.requests.some((r) => r.data.request_id === requestId))
    throw new Error("project_unavailable");
  const summary = fixtureSummary(snapshot, { by: "day", from: localDay(now), to: localDay(now) });
  const held = heldTokens(snapshot.attempts);
  const pending = snapshot.attempts.reduce((n, a) => n + (a.pendingTokens ?? 0), 0);
  const spent =
    (summary.total.spent ?? 0) + snapshot.attempts.reduce((n, a) => n + (a.fixtureSettledTokens ?? 0), 0);
  const request = snapshot.requests.find((r) => r.data.request_id === requestId);
  const runs = snapshot.stageRuns.filter((r) => r.data.request_id === requestId);
  const attempts = snapshot.attempts.filter((a) =>
    runs.some((r) => r.data.stage_run_id === a.data.stage_run_id),
  );
  const requestSpent = attempts.reduce(
    (n, a) =>
      n +
      (a.fixtureSettledTokens ?? 0) +
      (a.usage ?? []).reduce((sum, u) => sum + (u.input_total ?? 0) + (u.output_total ?? 0), 0),
    0,
  );
  const requestHeld = heldTokens(attempts);
  const limit = request
    ? request.fixtureLimitTokens === undefined
      ? (registry.workflows[request.workflow].budget?.max_tokens ?? null)
      : request.fixtureLimitTokens
    : null;
  return {
    time: request
      ? {
          limitMinutes:
            request.fixtureLimitMinutes ?? registry.workflows[request.workflow].budget?.max_minutes ?? null,
          usedMinutes: Math.floor(
            attempts.reduce(
              (n, a) =>
                n +
                Math.max(0, (new Date(a.endedAt ?? now).getTime() - new Date(a.startedAt).getTime()) / 1000),
              0,
            ) / 60,
          ),
        }
      : null,
    funds: [
      ...(request
        ? [
            {
              scope: "request" as const,
              key: requestId!,
              period: null,
              limit,
              spent: requestSpent,
              held: requestHeld,
              pending: attempts.reduce((n, a) => n + (a.pendingTokens ?? 0), 0),
              available: limit === null ? null : limit - requestSpent - requestHeld,
            },
          ]
        : []),
      {
        scope: "project_day",
        key: snapshot.projectId,
        period: localDay(now),
        limit: 2000000,
        spent,
        held,
        pending,
        available: 2000000 - spent - held,
      },
    ],
  };
}
