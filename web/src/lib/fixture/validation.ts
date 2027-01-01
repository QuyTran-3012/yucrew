import { Ajv2020, type ValidateFunction } from "ajv/dist/2020.js";
import contextPack from "@contracts/context-pack.json";
import intakeFacts from "@contracts/intake-facts.json";
import systemDesign from "@contracts/system-design.json";
import designReview from "@contracts/design-review.json";
import { validLinks, linkErrors } from "./links";
import request from "@contracts/request.json";
import task from "@contracts/task.json";
import stageRun from "@contracts/stage-run.json";
import attempt from "@contracts/attempt.json";
import approval from "@contracts/approval.json";
import carryover from "@contracts/approval-carryover.json";
import envelope from "@contracts/artifact-envelope.json";
import acceptance from "@contracts/acceptance.json";
import plan from "@contracts/plan.json";
import verify from "@contracts/verify.json";
import browserQa from "@contracts/browser-qa.json";
import designCheck from "@contracts/design-check.json";
import tokens from "@contracts/tokens.json";
import prototype from "@contracts/prototype.json";
import security from "@contracts/security.json";
import review from "@contracts/review.json";
import evidence from "@contracts/evidence.json";
import pr from "@contracts/pull-request-ref.json";
import repro from "@contracts/repro.json";
import handoff from "@contracts/handoff.json";
import usage from "@contracts/usage-record.json";
import event from "@contracts/stream-event.json";
import record from "@contracts/system-record.json";
import type { FixtureSnapshot } from "./state";
const ajv = new Ajv2020({ strict: false, allErrors: true });
ajv.addFormat(
  "date-time",
  (s: string) =>
    /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?(Z|[+-]\d{2}:\d{2})$/.test(s) &&
    Number.isFinite(Date.parse(s)),
);
const schemas = {
  context_pack: contextPack,
  intake_facts: intakeFacts,
  system_design: systemDesign,
  system_design_review: designReview,
  request,
  task,
  stageRun,
  attempt,
  approval,
  carryover,
  envelope,
  acceptance,
  plan,
  verify,
  browser_qa: browserQa,
  design_check: designCheck,
  tokens,
  prototype,
  security,
  review,
  evidence,
  pr,
  repro,
  handoff,
  usage,
  event,
  record,
};
const text = { type: "string", minLength: 1 };
const nullableText = { anyOf: [text, { type: "null" }] };
const integer = { type: "integer", minimum: 0 };
const bool = { type: "boolean" };
const array = (items: object) => ({ type: "array", items });
const object = (properties: object) => ({
  type: "object",
  properties,
  required: Object.keys(properties),
  additionalProperties: false,
});
const ref = (name: string) => ({ $ref: name });
const version = { revision: { type: "integer", minimum: 1 }, etag: text };
const view = (name: string, extra = {}) => object({ data: ref(name), ...version, ...extra });
const content = {
  oneOf: [
    ...[
      "context_pack",
      "intake_facts",
      "system_design",
      "system_design_review",
      "plan",
      "acceptance",
      "verify",
      "browser_qa",
      "design_check",
      "tokens",
      "prototype",
      "security",
      "review",
      "evidence",
      "pr",
      "repro",
      "handoff",
    ].map((kind) => object({ kind: { const: kind }, value: ref(kind) })),
    object({ kind: { const: "text" }, value: { type: "string" } }),
  ],
};
const step = object({
  stageId: text,
  scope: { enum: ["task", "request"] },
  taskKey: nullableText,
  skipped: bool,
  reason: nullableText,
});
const planView = {
  ...view("plan", { artifactId: text, createdAt: text }),
  properties: {
    data: ref("plan"),
    ...version,
    artifactId: text,
    createdAt: text,
    refinement: {
      anyOf: [
        object({
          approvedVersion: integer,
          approvedDigest: text,
          approvedPlan: ref("plan"),
          pieces: array(object({ taskKey: text, splitFrom: text })),
        }),
        { type: "null" },
      ],
    },
  },
};
const designView = object({
  ...version,
  digest: text,
  artifactIds: array(text),
  createdAt: text,
  feedback: nullableText,
});
const requestFlags = object({
  touches_ui: bool,
  touches_backend: bool,
  has_approved_baseline: bool,
  design_choice: { enum: ["auto", "always", "skip", null] },
  design: { enum: ["none", "delta", "full", null] },
  design_large: { anyOf: [bool, { type: "null" }] },
});
requestFlags.required = requestFlags.required.filter(
  (key) => !["design_choice", "design", "design_large"].includes(key),
);
const requestView = view("request", {
  title: text,
  description: nullableText,
  workflow: text,
  flags: requestFlags,
  createdAt: text,
  updatedAt: text,
  draft: bool,
  currentStageId: nullableText,
  cursor: integer,
  steps: array(step),
  plans: array(planView),
  designFeedback: nullableText,
  designReview: object({
    state: text,
    findings: array({ type: "object" }),
    leftAfterRepair: { type: "boolean" },
    sameCli: { type: ["boolean", "null"] },
  }),
  designs: array(designView),
  carryovers: array(view("carryover")),
  headSha: text,
  baseSha: text,
  previousStatus: nullableText,
  waitingForBase: bool,
  quotaWait: {
    anyOf: [
      { type: "null" },
      object({
        cli: { enum: ["claude", "codex"] },
        since: nullableText,
        nextTryAt: text,
        resetAt: nullableText,
      }),
    ],
  },
  blockedFund: { enum: ["global_day", "project_day", "request", "task", "stage", null] },
  merge: {
    anyOf: [
      { type: "null" },
      object({
        state: { enum: ["waiting_github", "merged"] },
        receipt: { anyOf: [ref("record"), { type: "null" }] },
        sha: nullableText,
      }),
    ],
  },
});
requestView.required = requestView.required.filter((key) => key !== "waitingForBase");
Object.assign(requestView.properties, {
  blockedReason: nullableText,
  outsideStackChoice: { anyOf: [{ type: "object" }, { type: "null" }] },
  canImportLibrary: bool,
  baseFetchedAt: nullableText,
  baseRefreshError: nullableText,
  fixtureCurrentState: object({ baseSha: text, write: array(text), existing: array(text) }),
  fixtureLimitTokens: { type: "integer", minimum: 0 },
  fixtureLimitMinutes: { type: "integer", minimum: 0 },
});
const gateProperties = {
  projectId: text,
  requestId: text,
  gateRunId: text,
  gate: { enum: ["plan", "design", "pr"] },
  targetRevision: { type: "integer", minimum: 1 },
  ...version,
  digest: text,
  openedAt: text,
  blockers: array(text),
};
const withRuntime = <T extends { properties: object }>(schema: T) => ({
  ...schema,
  properties: {
    ...schema.properties,
    outsideStacks: array({ type: "object" }),
    canImportLibrary: bool,
    enabledClis: array(text),
    runtime: object({ cli: text, available: bool, reason: nullableText }),
  },
});
const decided = object({
  ...gateProperties,
  state: { const: "decided" },
  decisionId: text,
  decision: { enum: ["approve", "request_changes"] },
  actor: text,
  decidedAt: text,
  comment: nullableText,
  approval: ref("approval"),
  active: bool,
});
const gate = {
  oneOf: [
    object({ ...gateProperties, state: { const: "pending" } }),
    object({
      ...gateProperties,
      state: { const: "closed" },
      closedAt: text,
      closedReason: { enum: ["request_cancelled", "pr_closed", "superseded"] },
    }),
    {
      ...decided,
      properties: { ...decided.properties, closedAt: text, closedReason: { const: "superseded" } },
    },
  ].map(withRuntime),
};
const nullableNumber = { anyOf: [integer, { type: "null" }] };
const result = {
  type: "object",
  required: ["kind", "value"],
  properties: {
    kind: { const: "recorded" },
    value: {
      oneOf: [
        object({ key: text }),
        object({ decisionId: text }),
        object({ threadId: text, revision: integer }),
        object({ requestId: text, revision: integer }),
      ],
    },
  },
  additionalProperties: false,
};
const optionalAttemptView = (extra: object) => {
  const schema = view("attempt", extra);
  Object.assign(schema.properties, { fixtureSettledTokens: { type: "integer", minimum: 0 } });
  return schema;
};
const properties = {
  projectId: text,
  projectName: text,
  repositoryHasCode: { type: ["boolean", "null"] },
  streamSeq: integer,
  requests: array(requestView),
  tasks: array(
    view("task", {
      title: text,
      tokenEstimate: object({ value: integer, estimated: { const: true } }),
      retryCount: integer,
      retryCounts: object({ temporary: integer, fix: integer, scope: integer }),
      retryKind: { enum: ["temporary", "fix", "scope"] },
      reconciled: bool,
      reservedTokens: nullableNumber,
      pendingTokens: nullableNumber,
    }),
  ),
  gates: array(gate),
  stageRuns: array(view("stageRun")),
  attempts: array(
    optionalAttemptView({
      startedAt: text,
      endedAt: nullableText,
      usage: { anyOf: [array(ref("usage")), { type: "null" }] },
      budget: {
        anyOf: [
          { type: "null" },
          object({ max_minutes: { type: "number", exclusiveMinimum: 0 }, max_tokens: nullableNumber }),
        ],
      },
      inputArtifactIds: array(text),
      outputArtifactIds: array(text),
      checkpoint: { anyOf: [ref("record"), { type: "null" }] },
      commands: array(
        object({
          command: text,
          result: nullableText,
          exitCode: { anyOf: [{ type: "integer" }, { type: "null" }] },
          durationSeconds: { anyOf: [{ type: "number", minimum: 0 }, { type: "null" }] },
        }),
      ),
      reservedTokens: nullableNumber,
      pendingTokens: nullableNumber,
      switchRefused: nullableText,
      accountLabel: nullableText,
      route: {
        anyOf: [
          { type: "null" },
          object({
            reason: text,
            skipped: array(object({ cli: text, accountLabel: nullableText, code: text })),
          }),
        ],
      },
    }),
  ),
  artifacts: array(view("envelope", { content })),
  events: array(ref("event")),
  managerDecisions: array(
    object({
      ...version,
      code: text,
      at: text,
      requestId: text,
      source: { const: "policy" },
      cause: text,
      action: text,
      remainingRetries: integer,
    }),
  ),
  fleet: array(
    object({
      ...version,
      role: text,
      executor: text,
      status: { enum: ["running", "idle"] },
      runs: integer,
      passed: integer,
      tokens: nullableNumber,
    }),
  ),
  commandLog: array(object({ ...version, operation: text, at: text, actor: text })),
  diffs: array(
    object({ ...version, requestId: text, headSha: text, text: { type: "string" }, files: array(text) }),
  ),
  prChecks: array(object({ ...version, requestId: text, headSha: text, code: text, passed: bool })),
  receipts: array(object({ operation: text, key: text, body: text, result })),
};
// Ajv sinh code khi compile và cả khi addSchema, CSP của console cấm việc đó.
// Module này vẫn được nạp ở chế độ API, nên chỉ làm khi chế độ fixture cần.
let compiled: ValidateFunction<FixtureSnapshot> | undefined;
function shape() {
  if (compiled) return compiled;
  for (const [name, schema] of Object.entries(schemas)) ajv.addSchema(schema, name);
  compiled = ajv.compile<FixtureSnapshot>({
    ...object(properties),
    required: Object.keys(properties).filter((key) => key !== "repositoryHasCode"),
    properties: {
      ...properties,
      notice: { const: "reset" },
      designThreads: array(
        object({
          requestId: text,
          id: text,
          body: { type: "string" },
          targetKind: { enum: ["component", "token", "screen", "node"] },
          targetId: text,
          openedDigest: text,
          createdAt: text,
          status: { enum: ["open", "closed"] },
          revision: integer,
          closedAt: nullableText,
          closeReason: nullableText,
        }),
      ),
    },
  });
  return compiled;
}
export function validateSnapshot(value: unknown): value is FixtureSnapshot {
  if (!shape()(value)) return false;
  return validLinks(value);
}

export function validationErrors(): string {
  const { errors } = shape();
  return errors?.length ? ajv.errorsText(errors.slice(0, 5)) : linkErrors();
}
