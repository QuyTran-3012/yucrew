import { skillAddApi } from "./skill-add-client";
import { systemApi } from "./system-client";
import { skillsApi } from "./skills-client";
import { managerApi } from "./manager-client";
import { githubTokenApi } from "./github-token-client";
import { askManagerApi } from "./ask-manager-client";
import { agentSuggestionsApi } from "./agent-suggestions-client";
import { agentActivationApi } from "./agent-activation-client";
import { agentDraftsApi } from "./agent-drafts-client";
import { agentManagementApi } from "./agent-management-client";
import { accountsApi } from "./accounts-client";
import { assignmentsApi } from "./assignments-client";
import type {
  BlockedReason,
  CommandResult,
  DecisionInput,
  NewRequest,
  RepositoryCheck,
  RepositoryClient,
  RepositoryCommandResult,
  RepositoryOperationView,
  RepositoryResult,
  RepositoryView,
  StudioClient,
  StudioSnapshot,
  WriteKey,
} from "../studio-client";
import { sameOriginStatusUrl } from "../studio-client";
import { createEventStream, type EventSourceLike } from "./event-stream";
import { evaluationApi } from "./evaluation-client";
import { knowledgeApi } from "./knowledge-client";
import { libraryApi } from "./library-client";
import { apiError, jsonObject, stringField } from "./errors";
import { fetchRead } from "./retry";
import { writeStatus } from "./write-status";

type Options = {
  origin: string;
  fetch: typeof fetch;
  eventSource: (url: string) => EventSourceLike;
  online(): boolean;
  onSessionEnded?(): void;
};
const enc = encodeURIComponent;
const bodyOf = (input: unknown, keys: readonly string[]) => {
  const source = input as Record<string, unknown>;
  return Object.fromEntries(keys.filter((key) => source[key] !== undefined).map((key) => [key, source[key]]));
};
const result = (payload: Record<string, unknown>): CommandResult<unknown> => {
  switch (payload.kind) {
    case "recorded":
      return { kind: "recorded", value: payload.value };
    case "pending":
      return { kind: "pending", statusUrl: translateStatus(String(payload.status_url ?? ""), payload) };
    case "conflict": {
      const value = jsonObject(payload.value);
      return {
        kind: "conflict",
        code: String(payload.code ?? "conflict"),
        ...(typeof value?.projectId === "string" && typeof value.projectName === "string"
          ? { project: { projectId: value.projectId, projectName: value.projectName } }
          : {}),
      };
    }
    case "stale":
      return { kind: "stale", currentRevision: Number(payload.current_revision) };
    case "precondition_required":
      return { kind: "precondition_required", reloadUrl: String(payload.reload_url ?? "") };
    case "blocked":
      return {
        kind: "blocked",
        reasons: Array.isArray(payload.reasons)
          ? payload.reasons.filter((reason): reason is string => typeof reason === "string")
          : [],
        ...(Array.isArray(payload.requestKeys) ? { requestKeys: payload.requestKeys } : {}),
      } as CommandResult<unknown>;
    default:
      throw apiError("response_lost");
  }
};
function translateStatus(value: string, context: Record<string, unknown>): string {
  const projectId = String(context.projectId ?? "");
  const repositoryId = String(context.repositoryId ?? "");
  const url = new URL(value, "http://status.invalid");
  const parts = url.pathname.split("/");
  const operation = parts.at(-1);
  if (url.pathname.includes("/repository-operations/") && projectId && repositoryId && operation)
    return `/workspace/repositories/${enc(repositoryId)}?project=${enc(projectId)}&operation=${enc(operation)}`;
  if (repositoryId) return `/workspace/repositories/${enc(repositoryId)}?project=${enc(projectId)}`;
  if (context.registerRepository) return `/workspace/repositories?project=${enc(projectId)}`;
  return value;
}

export function createApiClient(options: Options): StudioClient {
  let csrf: string | null = null;
  let csrfRequest: Promise<string> | null = null;
  let ended = false;
  const sessionEnded = () => {
    if (!ended) {
      ended = true;
      options.onSessionEnded?.();
    }
  };
  async function request(
    path: string,
    init: RequestInit = {},
    allowServiceUnavailable = false,
  ): Promise<Response> {
    const write = (init.method ?? "GET").toUpperCase() !== "GET";
    const id = Symbol();
    try {
      const response = await fetchRead(
        options.fetch,
        `${options.origin}${path}`,
        {
          ...init,
          credentials: "same-origin",
        },
        write ? () => writeStatus.retry(id) : undefined,
      );
      if (response.status === 401) {
        sessionEnded();
        throw apiError("session_required");
      }
      // 503 mà nơi gọi tự đọc là câu trả lời rõ ràng của máy chủ, không phải mất lệnh.
      if (response.status >= 500 && !(allowServiceUnavailable && response.status === 503))
        throw apiError("response_lost");
      if (write) writeStatus.finish(id, response.ok ? "success" : "other");
      return response;
    } catch (error) {
      if (write)
        writeStatus.finish(
          id,
          error instanceof Error && error.message === "session_required" ? "other" : "lost",
        );
      if (error instanceof Error && ["session_required", "response_lost"].includes(error.message))
        throw error;
      throw apiError("response_lost");
    }
  }
  async function json(response: Response): Promise<unknown> {
    try {
      return await response.json();
    } catch {
      throw apiError("response_lost");
    }
  }
  async function token(): Promise<string> {
    if (csrf) return csrf;
    csrfRequest ??= (async () => {
      const response = await request("/api/v1/session");
      const payload = jsonObject(await json(response));
      const value = stringField(payload, "csrfToken");
      if (!value) throw apiError("response_lost");
      csrf = value;
      return value;
    })().finally(() => {
      csrfRequest = null;
    });
    return csrfRequest;
  }
  async function read(path: string, notFoundCode = "project_unavailable"): Promise<unknown> {
    const response = await request(path);
    if (!response.ok) {
      if (response.status === 404) throw apiError(notFoundCode);
      return unexpected(await json(response));
    }
    return json(response);
  }
  function unexpected(payload: unknown): never {
    const code = stringField(payload, "code");
    throw apiError(code ?? "response_lost");
  }
  async function command(
    projectId: string,
    path: string,
    input: WriteKey,
    fields: readonly string[],
    context: Record<string, unknown> = {},
    method: "POST" | "DELETE" | "PUT" = "POST",
  ): Promise<CommandResult<unknown>> {
    if (!options.online()) return { kind: "blocked", reasons: ["offline"] };
    if (stream.isLocked(projectId)) return { kind: "blocked", reasons: ["stream_gap"] };
    const tokenValue = await token();
    const headers: Record<string, string> = {
      "Content-Type": "application/json",
      "Idempotency-Key": input.idempotencyKey,
      "X-CSRF-Token": tokenValue,
    };
    const etag = (input as { etag?: string }).etag;
    if (etag) headers["If-Match"] = etag;
    const response = await request(path, {
      method,
      headers,
      body: JSON.stringify(bodyOf(input, fields)),
    });
    if (response.status === 403) {
      const payload = jsonObject(await json(response));
      if (payload?.code === "invalid_csrf") {
        csrf = null;
        throw apiError("response_lost");
      }
      unexpected(payload);
    }
    if (response.status === 404) return { kind: "blocked", reasons: ["project_unavailable"] };
    if (response.status === 422) {
      const payload = jsonObject(await json(response));
      if (!payload) throw apiError("response_lost");
      if (payload.code === "invalid_idempotency_key")
        return { kind: "blocked", reasons: ["invalid_idempotency_key"] };
      if (
        !["blocked", "conflict", "stale", "precondition_required", "pending", "recorded"].includes(
          String(payload.kind),
        )
      )
        unexpected(payload);
      return result({ ...payload, projectId, ...context }) as CommandResult<
        { decisionId: string } | { requestId: string; revision: number } | { key: string }
      >;
    }
    if (![200, 201, 202, 409, 412, 428].includes(response.status)) unexpected(await json(response));
    const payload = jsonObject(await json(response));
    if (!payload) throw apiError("response_lost");
    if (
      response.status === 409 &&
      typeof payload.code === "string" &&
      ["snapshot_incompatible", "snapshot_missing", "snapshot_corrupt", "snapshot_invalid"].includes(
        payload.code,
      )
    )
      return { kind: "blocked", reasons: [payload.code as BlockedReason] };
    return result({ ...payload, projectId, ...context });
  }
  async function firstRun(): Promise<import("../studio-client").FirstRunView> {
    const response = await request("/api/v1/first-run");
    if (!response.ok) unexpected(await json(response));
    return (await json(response)) as import("../studio-client").FirstRunView;
  }
  async function changeFirstRun(
    input: import("../studio-client").FirstRunWrite,
  ): Promise<import("../studio-client").FirstRunView> {
    if (!options.online()) throw apiError("offline");
    const tokenValue = await token();
    const headers: Record<string, string> = {
      "Content-Type": "application/json",
      "Idempotency-Key": input.idempotencyKey,
      "If-Match": input.etag,
      "X-CSRF-Token": tokenValue,
    };
    const body = Object.fromEntries(
      ["revision", "mode", "recoveryConfirmed", "skippedSteps", "closed"]
        .filter((key) => (input as unknown as Record<string, unknown>)[key] !== undefined)
        .map((key) => [key, (input as unknown as Record<string, unknown>)[key]]),
    );
    const response = await request("/api/v1/first-run", {
      method: "POST",
      headers,
      body: JSON.stringify(body),
    });
    if (!response.ok) unexpected(await json(response));
    return (await json(response)) as import("../studio-client").FirstRunView;
  }
  const fetchSnapshot = async (projectId: string) => {
    const value = jsonObject(await read(`/api/v1/projects/${enc(projectId)}/snapshot`));
    if (!value || typeof value.streamSeq !== "number") throw apiError("response_lost");
    const typed = value as unknown as StudioSnapshot;
    return typed;
  };
  const snapshot = async (projectId: string) => {
    const value = await fetchSnapshot(projectId);
    stream.noteSnapshot(projectId, value);
    return value;
  };
  const stream = createEventStream({
    origin: options.origin,
    eventSource: options.eventSource,
    snapshot: fetchSnapshot,
    onSessionEnded: sessionEnded,
  });
  const repository: RepositoryClient = {
    ...githubTokenApi({ request, json, token }),
    async listRepositories(projectId, cursor) {
      const query = new URLSearchParams({ limit: "50" });
      if (cursor) query.set("cursor", cursor);
      const payload = jsonObject(await read(`/api/v1/projects/${enc(projectId)}/repositories?${query}`));
      if (!payload) throw apiError("response_lost");
      return {
        items: (payload.items ?? []) as RepositoryView["data"][],
        ...(payload.nextCursor ? { nextCursor: String(payload.nextCursor) } : {}),
      };
    },
    async getRepository(projectId, id) {
      const payload = jsonObject(await read(`/api/v1/projects/${enc(projectId)}/repositories/${enc(id)}`));
      if (!payload) throw apiError("response_lost");
      return payload.data as RepositoryView["data"];
    },
    async getRepositoryView(projectId, id) {
      return (await read(
        `/api/v1/projects/${enc(projectId)}/repositories/${enc(id)}`,
      )) as unknown as RepositoryView;
    },
    async listRepositoryOperations(projectId, id) {
      const payload = jsonObject(
        await read(`/api/v1/projects/${enc(projectId)}/repositories/${enc(id)}/operations?limit=200`),
      );
      if (!payload) throw apiError("response_lost");
      return (payload.items ?? []) as RepositoryOperationView[];
    },
    async getOperation(projectId, id) {
      const payload = jsonObject(
        await read(`/api/v1/projects/${enc(projectId)}/repository-operations/${enc(id)}`),
      );
      if (!payload) throw apiError("response_lost");
      return payload.data as RepositoryOperationView["data"];
    },
    async listRepositoryProfiles(projectId) {
      return (await read(`/api/v1/projects/${enc(projectId)}/repository-profiles`)) as string[];
    },
    async registerRepository(input) {
      return command(
        input.projectId,
        `/api/v1/projects/${enc(input.projectId)}/repositories`,
        input,
        ["url", "profileRef", "defaultBranch"],
        { repositoryId: "", registerRepository: true },
      ) as Promise<RepositoryResult>;
    },
    async checkRepositoryAccess(input) {
      return command(
        input.projectId,
        `/api/v1/projects/${enc(input.projectId)}/repositories/check`,
        input,
        ["url", "profileRef", "defaultBranch"],
        { registerRepository: true },
      ) as Promise<RepositoryCommandResult<RepositoryCheck>>;
    },
    async repositoryCommand(input) {
      const path = `/api/v1/projects/${enc(input.projectId)}/repositories/${enc(input.repositoryId)}/${input.action}`;
      return command(input.projectId, path, input, ["revision"], {
        repositoryId: input.repositoryId,
      }) as Promise<RepositoryResult>;
    },
    async codeMapCommand(input) {
      const path = `/api/v1/projects/${enc(input.projectId)}/repositories/${enc(input.repositoryId)}/code-map${input.enabled === undefined ? "/rebuild" : ""}`;
      try {
        return (await command(
          input.projectId,
          path,
          input,
          input.enabled === undefined ? ["revision"] : ["revision", "enabled"],
          { repositoryId: input.repositoryId },
        )) as RepositoryResult;
      } catch (error) {
        if (error instanceof Error && error.message === "owner_required")
          return { kind: "blocked", reasons: ["owner_required"] };
        throw error;
      }
    },
    async updateRepositoryProfile(input) {
      const path = `/api/v1/projects/${enc(input.projectId)}/repositories/${enc(input.repositoryId)}/profile`;
      const fields = [
        "revision",
        ...(input.profileRef === undefined ? [] : ["profileRef"]),
        ...(input.defaultBranch === undefined ? [] : ["defaultBranch"]),
      ];
      return command(input.projectId, path, input, fields, {
        repositoryId: input.repositoryId,
      }) as Promise<RepositoryResult>;
    },
  };
  async function bootstrap(path: string, body?: unknown, key?: string): Promise<unknown> {
    const response = await request(
      path,
      body === undefined
        ? {}
        : {
            method: "POST",
            headers: {
              "Content-Type": "application/json",
              "X-CSRF-Token": await token(),
              ...(key ? { "Idempotency-Key": key } : {}),
            },
            body: JSON.stringify(body),
          },
      true,
    );
    const payload = await json(response);
    if (!response.ok) {
      if (stringField(payload, "code") === "invalid_csrf") {
        csrf = null;
        throw apiError("response_lost");
      }
      const reasons = (payload as { reasons?: unknown })?.reasons;
      const reason = Array.isArray(reasons) && typeof reasons[0] === "string" ? reasons[0] : undefined;
      const error = apiError(reason ?? stringField(payload, "code") ?? "response_lost");
      Object.assign(error, { input: stringField(payload, "input") });
      throw error;
    }
    return payload;
  }
  /** Lệnh của đường bootstrap: chỉ "recorded" là xong, còn lại ném mã. */
  async function recorded<T>(path: string, body: unknown, key: string): Promise<T> {
    const response = result((await bootstrap(path, body, key)) as Record<string, unknown>);
    if (response.kind === "recorded") return response.value as T;
    if (response.kind === "blocked") throw apiError(response.reasons[0] ?? "response_lost");
    throw apiError(response.kind === "conflict" ? response.code : "response_lost");
  }
  return {
    async designDiagram(projectId, artifactId, kind, language) {
      const response = await request(
        `/api/v1/projects/${enc(projectId)}/artifacts/${enc(artifactId)}/diagrams/${kind}?language=${language}`,
      );
      if (!response.ok) throw apiError(stringField(await json(response), "code") ?? "diagram_failed");
      return response.text();
    },
    firstRun,
    changeFirstRun,
    ...repository,
    createProject: (input, key) => recorded("/api/v1/projects", input, key),
    bootstrapTarget: (input) =>
      bootstrap("/api/v1/bootstrap/targets", input) as ReturnType<StudioClient["bootstrapTarget"]>,
    agreeBootstrap: (input, key) => recorded("/api/v1/bootstrap/intents", input, key),
    bootstrapProject: (id, input, key) =>
      recorded(`/api/v1/bootstrap/intents/${enc(id)}/project`, input, key),
    bootstrapRepository: (id, input, key) =>
      recorded(`/api/v1/projects/${enc(id)}/bootstrap/repository`, input, key),
    bootstrapScaffold: (id, input, key) =>
      recorded(`/api/v1/projects/${enc(id)}/bootstrap/scaffold`, input, key),
    bootstrapIntent: (id) =>
      bootstrap(`/api/v1/bootstrap/intents/${enc(id)}`) as ReturnType<StudioClient["bootstrapIntent"]>,
    bootstrapTemplates: () =>
      bootstrap("/api/v1/bootstrap/templates") as ReturnType<StudioClient["bootstrapTemplates"]>,
    bootstrapPreview: (input) =>
      bootstrap("/api/v1/bootstrap/previews", input) as ReturnType<StudioClient["bootstrapPreview"]>,
    bootstrapCompare: (left, right) =>
      bootstrap("/api/v1/bootstrap/previews/compare", { left, right }) as ReturnType<
        StudioClient["bootstrapCompare"]
      >,
    async listProjects() {
      return (await read("/api/v1/projects")) as unknown as { projectId: string; name: string }[];
    },
    snapshot,
    async agents() {
      const response = await options.fetch(`${options.origin}/api/v1/agents`, { credentials: "same-origin" });
      if (response.status === 503) throw apiError("context_config_unavailable");
      if (!response.ok) throw apiError("response_lost");
      return (await json(response)) as import("../studio-client").AgentsRegistry;
    },
    async testReport(projectId, requestId) {
      return (await read(
        `/api/v1/projects/${enc(projectId)}/requests/${enc(requestId)}/test-report`,
      )) as import("../studio-client").TestReportView;
    },
    async getDelivery(projectId, requestId) {
      return (await read(
        `/api/v1/projects/${enc(projectId)}/requests/${enc(requestId)}/delivery`,
      )) as import("../studio-client").DeliveryView;
    },
    async openPreview(input) {
      return command(
        input.projectId,
        `/api/v1/projects/${enc(input.projectId)}/requests/${enc(input.requestId)}/previews`,
        input,
        [],
      ) as Promise<CommandResult<import("../studio-client").OpenedPreview>>;
    },
    async currentPreview(projectId, requestId) {
      const response = await request(
        `/api/v1/projects/${enc(projectId)}/requests/${enc(requestId)}/previews/current`,
      );
      if (!response.ok) return unexpected(await json(response));
      return {
        ...((await json(response)) as import("@/generated/api").components["schemas"]["CurrentPreview"]),
        etag: response.headers.get("ETag"),
      };
    },
    async closePreview(input) {
      return command(
        input.projectId,
        `/api/v1/projects/${enc(input.projectId)}/requests/${enc(input.requestId)}/previews/${enc(input.previewId)}`,
        input,
        [],
        {},
        "DELETE",
      );
    },
    async context(projectId, runId) {
      return (await read(
        `/api/v1/projects/${enc(projectId)}/stage-runs/${enc(runId)}/context`,
      )) as import("../studio-client").ContextTrace;
    },
    screenshotUrl(projectId, requestId, sha256) {
      return /^[a-f0-9]{64}$/i.test(sha256)
        ? `${options.origin}/api/v1/projects/${enc(projectId)}/requests/${enc(requestId)}/images/${sha256}`
        : null;
    },
    outputUrl(projectId, runId, number, sha256) {
      return `${options.origin}/api/v1/projects/${enc(projectId)}/stage-runs/${enc(runId)}/attempts/${number}/outputs/${enc(sha256)}`;
    },
    ...accountsApi({
      request,
      json,
      token,
      online: options.online,
      forgetToken: () => {
        csrf = null;
      },
    }),
    ...managerApi({ request, json, token }),
    ...assignmentsApi({
      request,
      json,
      token,
      online: options.online,
      forgetToken: () => {
        csrf = null;
      },
    }),
    ...agentManagementApi({ request, json }),
    ...agentDraftsApi({ request, json, token }),
    ...askManagerApi({ request, json, token }, { ...options, onSessionEnded: sessionEnded }),
    ...agentSuggestionsApi({ request, json, token }),
    ...agentActivationApi({ request, json, token }),
    ...evaluationApi({ request, json, command }),
    ...libraryApi({ request, json, token }),
    ...skillsApi({ request }),
    ...skillAddApi({ request, token }),
    ...systemApi({ request, token }),
    ...knowledgeApi({
      request,
      json,
      token,
      online: options.online,
      forgetToken: () => {
        csrf = null;
      },
    }),
    async portfolio(since) {
      return (await read(
        `/api/v1/portfolio?${new URLSearchParams({ since })}`,
        "all_projects_unavailable",
      )) as import("../studio-client").Portfolio;
    },
    async settings() {
      return (await read("/api/v1/settings", "owner_only")) as import("../studio-client").SettingsView;
    },
    async diagnostics(lang) {
      const value = await read(`/api/v1/diagnostics?${new URLSearchParams({ lang })}`, "owner_only");
      const payload = jsonObject(value);
      if (typeof payload?.text !== "string" || typeof payload.createdAt !== "string")
        throw apiError("response_lost");
      return { text: payload.text, createdAt: payload.createdAt };
    },
    async bootstrapTokenStatus() {
      return (await read(
        "/api/v1/bootstrap-token",
        "owner_only",
      )) as import("../studio-client").BootstrapTokenStatus;
    },
    async saveBootstrapToken(input, key, etag) {
      const commandInput = { ...input, idempotencyKey: key, etag, projectId: "" };
      const response = await command("", "/api/v1/bootstrap-token", commandInput, ["token", "revision"]);
      if (response.kind !== "recorded" && response.kind !== "pending")
        throw apiError(
          response.kind === "blocked" ? (response.reasons[0] ?? "response_lost") : response.kind,
        );
    },
    async removeBootstrapToken(revision, key, etag) {
      const commandInput = { revision, idempotencyKey: key, etag, projectId: "" };
      const response = await command("", "/api/v1/bootstrap-token/remove", commandInput, ["revision"]);
      if (response.kind !== "recorded" && response.kind !== "pending")
        throw apiError(
          response.kind === "blocked" ? (response.reasons[0] ?? "response_lost") : response.kind,
        );
    },
    async passwordLogin() {
      const response = await request("/api/v1/password-login");
      if (!response.ok) unexpected(await json(response));
      const value = (await json(response)) as { required: boolean; revision: number };
      return { ...value, etag: response.headers.get("ETag") ?? "" };
    },
    async changePasswordLogin(input) {
      const csrfToken = await token();
      const response = await options.fetch(`${options.origin}/api/v1/password-login`, {
        method: "POST",
        credentials: "same-origin",
        headers: {
          "Content-Type": "application/json",
          "X-CSRF-Token": csrfToken,
          "If-Match": input.etag,
          "Idempotency-Key": input.idempotencyKey,
        },
        body: JSON.stringify({
          required: input.required,
          revision: input.revision,
          ...(input.password === undefined ? {} : { password: input.password }),
        }),
      });
      if (response.ok) return;
      // 401 ở đây là sai mật khẩu hoặc hết phiên; chỉ hết phiên mới về trang đăng nhập.
      const failure = await json(response);
      if (stringField(failure, "code") === "unauthorized") sessionEnded();
      unexpected(failure);
    },
    async defaultLanguage() {
      const language = jsonObject(await read("/api/v1/session"))?.defaultLanguage;
      return language === "vi" || language === "en" ? language : null;
    },
    async setting(key) {
      const response = await request(`/api/v1/settings/${key}`);
      if (!response.ok) unexpected(await json(response));
      const value = jsonObject(await json(response));
      if (!value) throw apiError("response_lost");
      return {
        ...value,
        etag: response.headers.get("ETag") ?? "",
      } as import("../studio-client").SettingValue;
    },
    async changeSetting(input) {
      const reset = input.value === undefined;
      return command(
        "",
        `/api/v1/settings/${input.key}${reset ? "/default" : ""}`,
        { ...input, projectId: "" },
        reset ? ["revision"] : ["value", "revision", "realExecutionConfirmed"],
      ) as Promise<CommandResult<{ revision: number }>>;
    },
    async runtime() {
      return (await read("/api/v1/runtime")) as import("../studio-client").RuntimeView;
    },
    async runtimeProfile(profileId, enabled, input, key) {
      const result = await command(
        "",
        `/api/v1/runtime/profiles/${enc(profileId)}/${enabled ? "enable" : "disable"}`,
        {
          ...input,
          idempotencyKey: key,
          projectId: "",
        },
        enabled ? ["revision", "acceptTerms", "acceptExceptions"] : ["revision"],
      );
      if (result.kind === "recorded") return;
      if (result.kind === "blocked") throw apiError(result.reasons[0] ?? "profile_not_certified");
      if (result.kind === "conflict") throw apiError(result.code);
      if (result.kind === "stale") throw apiError("stale");
      if (result.kind === "precondition_required") throw apiError("precondition_required");
      throw apiError("response_lost");
    },
    async systemCertify(cli, key) {
      const response = await request("/api/v1/system/certify", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          "Idempotency-Key": key,
          "X-CSRF-Token": await token(),
        },
        body: JSON.stringify({ cli }),
      });
      if (!response.ok) unexpected(await json(response));
      return (await json(response)) as { commandId: string };
    },
    async systemCommand(id) {
      return (await read(`/api/v1/system/commands/${enc(id)}`)) as import("../system").Command;
    },
    async audit(projectId, query) {
      const params = new URLSearchParams();
      if (query.source) params.set("source", query.source);
      if (query.requestId) params.set("requestId", query.requestId);
      if (query.cursor) params.set("cursor", query.cursor);
      const path = projectId ? `/api/v1/projects/${enc(projectId)}/audit` : "/api/v1/audit";
      return (await read(
        `${path}?${params}`,
        projectId ? "project_unavailable" : "all_projects_unavailable",
      )) as import("../studio-client").AuditPage;
    },
    async guardrails(projectId) {
      return (await read(
        `/api/v1/projects/${enc(projectId)}/guardrails`,
      )) as import("../studio-client").GuardrailsView;
    },
    async usageSummary(projectId, options) {
      const query = new URLSearchParams({ by: options.by });
      if (options.from) query.set("from", options.from);
      if (options.to) query.set("to", options.to);
      return (await read(
        `/api/v1/projects/${enc(projectId)}/usage/summary?${query}`,
      )) as import("../studio-client").UsageSummary;
    },
    async usageCalls(projectId, options) {
      const query = new URLSearchParams({ by: options.by, key: options.key });
      if (options.from) query.set("from", options.from);
      if (options.to) query.set("to", options.to);
      if (options.cursor) query.set("cursor", options.cursor);
      query.set("limit", "50");
      return (await read(
        `/api/v1/projects/${enc(projectId)}/usage/calls?${query}`,
      )) as import("../studio-client").UsageCallPage;
    },
    async allUsageSummary(options) {
      const query = new URLSearchParams({ by: options.by });
      if (options.from) query.set("from", options.from);
      if (options.to) query.set("to", options.to);
      return (await read(
        `/api/v1/usage/summary?${query}`,
        "all_projects_unavailable",
      )) as import("../studio-client").UsageSummary;
    },
    async budget(projectId, requestId) {
      const query = requestId ? `?${new URLSearchParams({ requestId })}` : "";
      return (await read(
        `/api/v1/projects/${enc(projectId)}/budget${query}`,
      )) as import("../studio-client").UsageBudget;
    },
    async dailyLimit(projectId, cursor) {
      const query = cursor ? `?${new URLSearchParams({ cursor })}` : "";
      const path = projectId
        ? `/api/v1/projects/${enc(projectId)}/budget-policy${query}`
        : `/api/v1/budget-policy${query}`;
      const response = await request(path);
      if (!response.ok) {
        if (response.status === 404) throw apiError("project_unavailable");
        unexpected(await json(response));
      }
      const value = jsonObject(await json(response));
      if (!value) throw apiError("response_lost");
      return {
        ...value,
        etag: response.headers.get("ETag") ?? "",
      } as import("../studio-client").DailyLimitView;
    },
    async changeDailyLimit(input) {
      const path = input.projectId
        ? `/api/v1/projects/${enc(input.projectId)}/budget-policy`
        : "/api/v1/budget-policy";
      return command(input.projectId ?? "", path, { ...input, projectId: input.projectId ?? "" }, [
        "revision",
        "dayTokens",
        "alertPercent",
        "reason",
      ]) as Promise<CommandResult<{ revision: number }>>;
    },
    async dependencies(projectId, requestId) {
      return (await read(
        `/api/v1/projects/${enc(projectId)}/requests/${enc(requestId)}/dependencies`,
      )) as import("../studio-client").Dependencies;
    },
    async replaceDependencies(input) {
      return command(
        input.projectId,
        `/api/v1/projects/${enc(input.projectId)}/requests/${enc(input.requestId)}/dependencies`,
        input,
        ["needs", "seenRevision"],
        {},
        "PUT",
      ) as Promise<import("../studio-client").DependencyResult>;
    },
    async followUps(projectId, requestId) {
      return (await read(
        `/api/v1/projects/${enc(projectId)}/requests/${enc(requestId)}/follow-ups`,
      )) as import("../studio-client").FollowUps;
    },
    async createFollowUp(input) {
      return command(
        input.projectId,
        `/api/v1/projects/${enc(input.projectId)}/requests/${enc(input.requestId)}/follow-ups/${enc(input.key)}`,
        input,
        [],
      ) as Promise<CommandResult<import("../studio-client").FollowUpDraft>>;
    },
    async conflicts(projectId, requestId) {
      return (await read(
        `/api/v1/projects/${enc(projectId)}/requests/${enc(requestId)}/conflicts`,
      )) as import("../studio-client").Conflicts;
    },
    async pausePreview(projectId) {
      return (await read(
        `/api/v1/projects/${enc(projectId)}/requests/pause-all`,
      )) as import("../studio-client").PauseAllPreview;
    },
    async pauseAll(input) {
      return (await command(
        input.projectId,
        `/api/v1/projects/${enc(input.projectId)}/requests/pause-all`,
        input,
        ["digest"],
      )) as CommandResult<{ results: import("../studio-client").PauseAllResult[] }>;
    },
    async raiseBudget(input) {
      return command(
        input.projectId,
        `/api/v1/projects/${enc(input.projectId)}/requests/${enc(input.requestId)}/budget`,
        input,
        ["revision", "limitTokens", "limitMinutes"],
      ) as Promise<CommandResult<{ requestId: string; revision: number }>>;
    },
    async reservations(projectId, status, cursor) {
      const query = new URLSearchParams({ status });
      if (cursor) query.set("cursor", cursor);
      return (await read(
        `/api/v1/projects/${enc(projectId)}/reservations?${query}`,
      )) as import("@/generated/api").components["schemas"]["ReservationPage"];
    },
    async resolveReservation(input) {
      return command(
        input.projectId,
        `/api/v1/projects/${enc(input.projectId)}/reservations/${enc(input.reservationId)}/resolve`,
        input,
        ["actualTokens"],
      );
    },
    async serviceHealth() {
      return (await read("/api/v1/service-health")) as import("@/lib/studio-client").ServiceHealth;
    },
    subscribe(projectId, after, onChange, onStale) {
      return stream.subscribe(projectId, after, { onChange, onStale });
    },
    async getCommandStatus(statusUrl) {
      const safe = sameOriginStatusUrl(statusUrl, options.origin);
      const response = await request(new URL(safe).pathname + new URL(safe).search);
      if (response.status === 404) throw apiError("response_lost");
      if (!response.ok) unexpected(await json(response));
      const payload = jsonObject(await json(response));
      if (!payload) throw apiError("response_lost");
      return result(payload) as CommandResult<
        { decisionId: string } | { requestId: string; revision: number } | { key: string }
      >;
    },
    async designThreads(projectId, requestId) {
      return (await read(
        `/api/v1/projects/${enc(projectId)}/requests/${enc(requestId)}/design-threads`,
      )) as import("../studio-client").DesignThreadView[];
    },
    async openDesignThread(input) {
      return command(
        input.projectId,
        `/api/v1/projects/${enc(input.projectId)}/requests/${enc(input.requestId)}/design-threads`,
        input,
        ["targetKind", "targetId", "body", "digest"],
      );
    },
    async closeDesignThread(input) {
      return command(
        input.projectId,
        `/api/v1/projects/${enc(input.projectId)}/requests/${enc(input.requestId)}/design-threads/${enc(input.threadId)}/close`,
        input,
        ["revision", "reason"],
      );
    },
    async recordCurrentState(input) {
      return command(
        input.projectId,
        `/api/v1/projects/${enc(input.projectId)}/requests/current-state`,
        input,
        [],
      ) as Promise<CommandResult<{ key: string }>>;
    },
    async createRequest(input: NewRequest & WriteKey) {
      return command(input.projectId, `/api/v1/projects/${enc(input.projectId)}/requests`, input, [
        "title",
        "description",
        "workflow",
        "touchesUi",
        "touchesBackend",
        "hasApprovedBaseline",
        "draft",
        "designChoice",
      ]) as Promise<CommandResult<{ key: string }>>;
    },
    async recreateWithLibrary(input) {
      return command(
        input.projectId,
        `/api/v1/projects/${enc(input.projectId)}/requests/${enc(input.requestId)}/recreate-library`,
        input,
        ["revision"],
      ) as Promise<CommandResult<{ key: string }>>;
    },
    async decide(input: DecisionInput) {
      return command(
        input.projectId,
        `/api/v1/projects/${enc(input.projectId)}/requests/${enc(input.requestId)}/approvals`,
        input,
        [
          "gateRunId",
          "gate",
          "revision",
          "digest",
          "decision",
          "comment",
          "revise",
          "outsideStackChoice",
          "stackReplacement",
        ],
      ) as Promise<CommandResult<{ decisionId: string }>>;
    },
    async closePr(input, reason) {
      return command(
        input.projectId,
        `/api/v1/projects/${enc(input.projectId)}/requests/${enc(input.requestId)}/close-pr`,
        { ...input, reason } as WriteKey & { reason: string },
        ["gateRunId", "revision", "digest", "reason"],
      ) as Promise<CommandResult<{ requestId: string; revision: number }>>;
    },
    async control(input) {
      return command(
        input.projectId,
        `/api/v1/projects/${enc(input.projectId)}/requests/${enc(input.requestId)}/${input.action}`,
        input,
        ["revision"],
      ) as Promise<CommandResult<{ requestId: string; revision: number }>>;
    },
    async retry(input) {
      return command(
        input.projectId,
        `/api/v1/projects/${enc(input.projectId)}/tasks/${enc(input.taskId)}/retry`,
        input,
        ["revision"],
      ) as Promise<CommandResult<{ requestId: string; revision: number }>>;
    },
  };
}

// Kiểm tra các trường snapshot giữa hợp đồng giao diện và OpenAPI.
type ApiSnapshot = import("../../generated/api").components["schemas"]["ConsoleSnapshot"];
type EqualKeys<A, B> =
  Exclude<keyof A, keyof B> extends never ? (Exclude<keyof B, keyof A> extends never ? true : false) : false;
type RequiredNullable<T> = {
  [K in keyof T]-?: undefined extends T[K] ? never : null extends T[K] ? K : never;
}[keyof T];
type SameNullable<A, B> =
  Exclude<RequiredNullable<A>, RequiredNullable<B>> extends never
    ? Exclude<RequiredNullable<B>, RequiredNullable<A>> extends never
      ? true
      : false
    : false;
type Check<T extends true> = T;
type SnapshotKeys = Check<EqualKeys<Omit<StudioSnapshot, "notice">, ApiSnapshot>>;
type RequestKeys = Check<
  EqualKeys<
    Omit<
      StudioSnapshot["requests"][number],
      "fixtureLimitTokens" | "fixtureLimitMinutes" | "fixtureCurrentState"
    >,
    ApiSnapshot["requests"][number]
  >
>;
type TaskKeys = Check<EqualKeys<StudioSnapshot["tasks"][number], ApiSnapshot["tasks"][number]>>;
type GateKeys = Check<EqualKeys<StudioSnapshot["gates"][number], ApiSnapshot["gates"][number]>>;
type AttemptKeys = Check<
  EqualKeys<Omit<StudioSnapshot["attempts"][number], "fixtureSettledTokens">, ApiSnapshot["attempts"][number]>
>;
type RequestNulls = Check<SameNullable<StudioSnapshot["requests"][number], ApiSnapshot["requests"][number]>>;
type TaskNulls = Check<SameNullable<StudioSnapshot["tasks"][number], ApiSnapshot["tasks"][number]>>;
type AttemptNulls = Check<SameNullable<StudioSnapshot["attempts"][number], ApiSnapshot["attempts"][number]>>;
export type SnapshotContractCheck = [
  SnapshotKeys,
  RequestKeys,
  TaskKeys,
  GateKeys,
  AttemptKeys,
  RequestNulls,
  TaskNulls,
  AttemptNulls,
];
