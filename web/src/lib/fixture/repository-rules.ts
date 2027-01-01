import type { RepositoryAction, RepositoryBinding } from "@/generated/contracts";
import type {
  NewRepository,
  RepositoryReason,
  RepositoryResult,
  Versioned,
  WriteKey,
} from "../studio-client";
import { canonical, sha } from "./state";
import {
  profilePermissions,
  repositoryEtag,
  repositoryProfiles,
  type RepositoryState,
} from "./repository-state";
import { normalizeRepositoryUrl } from "./repository-url";
export { normalizeRepositoryUrl } from "./repository-url";
export type RepositoryInput =
  | { kind: "register"; input: NewRepository & WriteKey }
  | { kind: "command"; input: Versioned & { repositoryId: string; action: RepositoryAction } }
  | {
      kind: "profile";
      input: Versioned & { repositoryId: string; profileRef?: string; defaultBranch?: string };
    }
  | { kind: "map"; input: Versioned & { repositoryId: string; enabled?: boolean } }
  | { kind: "complete"; projectId: string; operationId: string };
export type RepositoryContext = {
  at: string;
  id: string;
  activeRequestKeys: string[];
  profiles?: string[];
  permissions?: (ref: string) => ReturnType<typeof profilePermissions>;
};
export function deliveryReasons(binding: RepositoryBinding): RepositoryReason[] {
  const reasons: RepositoryReason[] = [];
  if (binding.permissions.can_push !== true) reasons.push("push_required");
  if (binding.permissions.can_open_pr !== true) reasons.push("pr_required");
  return reasons;
}
export function validBranch(value: string) {
  return /^[a-z\d][a-z\d/_-]{0,99}$/i.test(value);
}
export function reduceRepository(
  state: RepositoryState,
  action: RepositoryInput,
  context: RepositoryContext,
): { next: RepositoryState; result: RepositoryResult } {
  const unchanged = (result: RepositoryResult) => ({ next: state, result });
  const blocked = (...reasons: RepositoryReason[]) => unchanged({ kind: "blocked", reasons });
  if (action.kind === "complete") return completeRepository(state, action, context);
  const input = action.input;
  if (!/^[a-z\d-]{1,100}$/i.test(input.idempotencyKey)) return blocked("invalid_idempotency_key");
  const url = action.kind === "register" ? normalizeRepositoryUrl(action.input.url) : null;
  if (action.kind === "register" && !url) return blocked("invalid_repository_url");
  if (
    (action.kind === "register" || action.kind === "profile") &&
    action.input.profileRef !== undefined &&
    !(context.profiles ?? repositoryProfiles).includes(action.input.profileRef)
  )
    return blocked("profile_unavailable");
  if (action.kind === "register" && !validBranch(action.input.defaultBranch ?? "main"))
    return blocked("invalid_branch");
  if (
    action.kind === "profile" &&
    action.input.defaultBranch !== undefined &&
    !validBranch(action.input.defaultBranch)
  )
    return blocked("invalid_branch");
  const body = canonical(
    action.kind === "register" ? { ...action, input: { ...action.input, url } } : action,
  );
  const receipt = state.receipts.find(
    (r) => r.projectId === input.projectId && r.key === input.idempotencyKey,
  );
  if (receipt)
    return unchanged(
      receipt.body === body ? receipt.result : { kind: "conflict", code: "idempotency_conflict" },
    );
  const next = structuredClone(state);
  const commit = (result: RepositoryResult) => {
    next.receipts.push({ projectId: input.projectId, key: input.idempotencyKey, body, result });
    return { next, result };
  };
  if (action.kind === "register") {
    if (state.repositories.some((r) => r.data.url === url || r.data.project_id === input.projectId))
      return unchanged({ kind: "conflict", code: "repository_already_bound" });
    const permissions = (context.permissions ?? profilePermissions)(action.input.profileRef);
    if (!permissions.can_read) return blocked("read_required");
    const repositoryId = `repository-${context.id}`;
    next.repositories.push({
      data: {
        repository_id: repositoryId,
        project_id: input.projectId,
        url: url!,
        default_branch: action.input.defaultBranch ?? "main",
        profile_ref: action.input.profileRef,
        permissions,
        permission_revision: 1,
        epoch: 1,
        revision: 1,
        status: "registered",
        checked_at: context.at,
        check_source: "fixture_profile",
        remote_sha: null,
        github_repo_id: 2000 + next.repositories.length,
        error_code: null,
      },
      etag: repositoryEtag(repositoryId, 1),
      clonePath: null,
      contextStale: false,
      canWrite: true,
      codeMap: {
        state: "none",
        commit: null,
        age: null,
        builtAt: null,
        behind: false,
        codeFiles: null,
        filesLeftOut: null,
        errorCode: null,
      },
      activeRequestKeys: [],
    });
    return commit({ kind: "recorded", value: { repositoryId } });
  }
  const repo = next.repositories.find(
    (r) => r.data.project_id === input.projectId && r.data.repository_id === action.input.repositoryId,
  );
  if (!repo) return blocked("project_unavailable");
  const binding = repo.data;
  if (!action.input.etag)
    return unchanged({ kind: "precondition_required", reloadUrl: "/workspace/repositories" });
  if (action.input.revision !== binding.revision || action.input.etag !== repo.etag)
    return unchanged({ kind: "stale", currentRevision: binding.revision });
  const bump = () => {
    binding.revision++;
    repo.etag = repositoryEtag(binding.repository_id, binding.revision);
  };
  if (action.kind === "map") {
    if (binding.status === "archived")
      return blocked(action.input.enabled === undefined ? "code_map_unavailable" : "repository_disabled");
    if (action.input.enabled === undefined) {
      if (repo.codeMap.state === "off" || binding.status !== "ready" || !binding.remote_sha)
        return blocked("code_map_unavailable");
      repo.codeMap = {
        state: "queued",
        commit: binding.remote_sha,
        age: null,
        builtAt: null,
        behind: false,
        codeFiles: null,
        filesLeftOut: null,
        errorCode: null,
      };
    } else {
      if (!action.input.enabled) {
        repo.codeMap.state = "off";
      } else if (binding.status === "ready" && binding.remote_sha) {
        if (repo.codeMap.builtAt && repo.codeMap.commit === binding.remote_sha) {
          repo.codeMap.state = "ready";
          repo.codeMap.behind = false;
        } else {
          repo.codeMap.state = "queued";
          if (!repo.codeMap.behind) repo.codeMap.commit = binding.remote_sha;
        }
        repo.codeMap.errorCode = null;
      } else {
        repo.codeMap.state = "none";
      }
      bump();
    }
    return commit({ kind: "recorded", value: { repositoryId: binding.repository_id } });
  }
  if (
    next.operations.some((o) => o.data.repository_id === binding.repository_id && o.data.status === "running")
  )
    return blocked("repository_busy");
  if (binding.status === "archived") return blocked("repository_disabled");
  if (action.kind === "profile") {
    if (action.input.profileRef === undefined && action.input.defaultBranch === undefined)
      return blocked("invalid_branch");
    if (action.input.profileRef !== undefined) {
      binding.profile_ref = action.input.profileRef;
      binding.permission_revision++;
      binding.permissions = { can_read: null, can_push: null, can_open_pr: null };
      binding.checked_at = null;
      binding.check_source = null;
    }
    if (action.input.defaultBranch !== undefined) binding.default_branch = action.input.defaultBranch;
    binding.epoch++;
    bump();
    return commit({ kind: "recorded", value: { repositoryId: binding.repository_id } });
  }
  const command = action.input.action;
  if (command === "archive" && context.activeRequestKeys.length)
    return unchanged({
      kind: "blocked",
      reasons: ["active_requests"],
      requestKeys: [...context.activeRequestKeys],
    });
  if (command === "disable" || command === "archive" || command === "enable") {
    const previousStatus = binding.status;
    if (command === "enable" && binding.status !== "disabled") return blocked("not_applicable");
    binding.status =
      command === "enable"
        ? binding.error_code === "clone_failed"
          ? "clone_failed"
          : binding.error_code === "sync_failed"
            ? "sync_failed"
            : binding.error_code === "read_required"
              ? "permission_denied"
              : repo.clonePath
                ? "ready"
                : "registered"
        : command === "archive"
          ? "archived"
          : "disabled";
    binding.epoch++;
    bump();
    next.operations.push({
      data: {
        operation_id: context.id,
        project_id: binding.project_id,
        repository_id: binding.repository_id,
        epoch: binding.epoch,
        action: command,
        status: "succeeded",
        error_code: null,
        trace_id: `trace-${context.id}`,
      },
      startedAt: context.at,
      finishedAt: context.at,
      retryEligible: false,
      previousStatus,
    });
    return commit({
      kind: "recorded",
      value: { repositoryId: binding.repository_id, operationId: context.id },
    });
  }
  if (binding.status === "disabled") return blocked("repository_disabled");
  if (
    command !== "check-access" &&
    (context.permissions ?? profilePermissions)(binding.profile_ref).can_read !== true
  )
    return blocked("read_required");
  if (command === "sync" && (!repo.clonePath || binding.status === "clone_failed"))
    return blocked("clone_required");
  const previousStatus = binding.status;
  binding.status = command === "check-access" ? "checking" : command === "clone" ? "cloning" : "syncing";
  bump();
  next.operations.push({
    data: {
      operation_id: context.id,
      project_id: binding.project_id,
      repository_id: binding.repository_id,
      epoch: binding.epoch,
      action: command,
      status: "running",
      error_code: null,
      trace_id: null,
    },
    startedAt: context.at,
    finishedAt: null,
    retryEligible: false,
    previousStatus,
  });
  return commit({
    kind: "pending",
    statusUrl: `/workspace/repositories/${encodeURIComponent(binding.repository_id)}?project=${encodeURIComponent(binding.project_id)}&operation=${encodeURIComponent(context.id)}`,
  });
}
function completeRepository(
  state: RepositoryState,
  action: Extract<RepositoryInput, { kind: "complete" }>,
  context: RepositoryContext,
): { next: RepositoryState; result: RepositoryResult } {
  const next = structuredClone(state);
  const operation = next.operations.find(
    (o) => o.data.project_id === action.projectId && o.data.operation_id === action.operationId,
  );
  const repo = next.repositories.find(
    (r) => r.data.repository_id === operation?.data.repository_id && r.data.project_id === action.projectId,
  );
  if (!operation || !repo)
    return { next: state, result: { kind: "blocked", reasons: ["project_unavailable"] } };
  const result: RepositoryResult = {
    kind: "recorded",
    value: { repositoryId: repo.data.repository_id, operationId: operation.data.operation_id },
  };
  if (operation.data.status !== "running") return { next: state, result };
  const binding = repo.data;
  const command = operation.data.action;
  const previousClones = state.operations.filter(
    (o) =>
      o.data.repository_id === binding.repository_id &&
      o.data.action === command &&
      o.data.status !== "running",
  ).length;
  const failed =
    binding.project_id === "fixture-sandbox" && command !== "check-access" && previousClones === 0;
  binding.permissions = (context.permissions ?? profilePermissions)(binding.profile_ref);
  binding.permission_revision++;
  binding.checked_at = context.at;
  binding.check_source = "fixture_profile";
  binding.github_repo_id ??= 2000 + next.repositories.indexOf(repo);
  if (operation.data.epoch !== binding.epoch || !binding.permissions.can_read) {
    binding.status = "permission_denied";
    binding.epoch++;
    binding.error_code = "read_required";
  } else if (command === "check-access") {
    binding.status =
      operation.previousStatus === "clone_failed"
        ? "clone_failed"
        : repo.clonePath
          ? operation.previousStatus === "sync_failed"
            ? "sync_failed"
            : "ready"
          : "registered";
    binding.error_code =
      binding.status === "clone_failed"
        ? "clone_failed"
        : binding.status === "sync_failed"
          ? "sync_failed"
          : null;
  } else if (failed) {
    binding.status = command === "clone" ? "clone_failed" : "sync_failed";
    binding.error_code = binding.status;
  } else {
    binding.status = "ready";
    binding.error_code = null;
    binding.remote_sha = sha([binding.repository_id, operation.data.operation_id]);
    repo.clonePath ??= `/worker/clones/${new URL(binding.url).pathname.slice(1)}`;
    if (command === "sync") {
      repo.contextStale = true;
    }
    repo.codeMap = {
      state: repo.codeMap.state === "off" ? "off" : "queued",
      commit: binding.remote_sha,
      age: null,
      codeFiles: null,
      filesLeftOut: null,
      errorCode: null,
    };
  }
  operation.data.status = failed || binding.status === "permission_denied" ? "failed" : "succeeded";
  operation.data.error_code = operation.data.status === "failed" ? binding.error_code : null;
  operation.data.trace_id = `trace-${operation.data.operation_id}`;
  operation.finishedAt = context.at;
  operation.retryEligible = operation.data.status === "failed";
  binding.revision++;
  repo.etag = repositoryEtag(binding.repository_id, binding.revision);
  for (const receipt of next.receipts)
    if (
      receipt.result.kind === "pending" &&
      new URL(receipt.result.statusUrl, "http://localhost").searchParams.get("operation") ===
        action.operationId
    )
      receipt.result = result;
  return { next, result };
}
