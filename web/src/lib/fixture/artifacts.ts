import type { ArtifactData, ArtifactView, RequestView, StudioSnapshot } from "../studio-client";
import { digest, etag, requireSha } from "./state";
export function addArtifact(
  s: StudioSnapshot,
  request: RequestView,
  runId: string,
  attemptId: string,
  content: ArtifactData,
  at: string,
  id: string,
  name: string = content.kind,
): ArtifactView {
  const run = s.stageRuns.find((r) => r.data.stage_run_id === runId);
  if (!run) throw new Error("missing_run");
  const previous = s.artifacts.findLast(
    (a) =>
      a.data.request_id === request.data.request_id && a.data.kind === name && a.data.stage_run_id === runId,
  );
  const revision = (previous?.revision ?? 0) + 1;
  const artifact: ArtifactView = {
    revision,
    etag: etag(id, revision),
    data: {
      id,
      kind: name,
      schema_version: 1,
      project_id: s.projectId,
      request_id: request.data.request_id,
      scope: run.data.scope,
      task_id: run.data.task_id ?? null,
      stage_run_id: runId,
      attempt_id: attemptId,
      base_sha: requireSha(request.baseSha),
      head_sha: requireSha(request.headSha),
      snapshot_id: `snapshot-${request.data.request_id}`,
      sha256: digest(content.value),
      created_at: at,
    },
    content: structuredClone(content),
  };
  s.artifacts.push(artifact);
  return artifact;
}
export function latestArtifact(
  s: StudioSnapshot,
  request: RequestView,
  kind: ArtifactData["kind"],
): ArtifactView | undefined {
  return s.artifacts.findLast(
    (a) =>
      a.data.request_id === request.data.request_id &&
      a.content.kind === kind &&
      (["plan", "acceptance", "context_pack", "tokens", "prototype", "design_check", "text"].includes(kind) ||
        a.data.head_sha === request.headSha),
  );
}
