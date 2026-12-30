import type { ArtifactView, DesignThreadView, StudioSnapshot } from "../studio-client";

type Item = { kind: DesignThreadView["targetKind"]; id: string; file?: string };
export type Thread = Omit<DesignThreadView, "place" | "etag"> & { requestId: string };
export function objectsFromArtifacts(artifacts: ArtifactView[]): Item[] {
  const found = new Map<string, Item>();
  const add = (item: Item) => found.set(`${item.kind}:${item.id}`, item);
  for (const { content } of artifacts) {
    if (content.kind === "prototype")
      content.value.components.created.forEach((v) => add({ kind: "component", id: v.name, file: v.path }));
    if (content.kind === "tokens") {
      Object.keys(content.value.used).forEach((id) => add({ kind: "token", id }));
      content.value.proposed.forEach((v) => add({ kind: "token", id: v.name }));
    }
    if (content.kind === "design_check")
      content.value.screenshots.forEach((v) => add({ kind: "screen", id: v.comparison_key }));
  }
  return [...found.values()];
}
export function objectsAt(s: StudioSnapshot, requestId: string, digest: string): Item[] | null {
  const rows = s.artifacts.filter(
    (a) =>
      a.data.request_id === requestId &&
      ["prototype", "tokens", "design_check"].includes(a.content.kind) &&
      s.stageRuns.some((r) => r.data.stage_run_id === a.data.stage_run_id && r.data.status !== "failed"),
  );
  const index = rows.findIndex((a) => a.content.kind === "design_check" && a.data.sha256 === digest);
  if (index < 0) return null;
  const newest = new Map<string, ArtifactView>();
  rows.slice(0, index + 1).forEach((a) => newest.set(a.content.kind, a));
  return objectsFromArtifacts([...newest.values()]);
}
export function newestCheck(s: StudioSnapshot, requestId: string) {
  return s.artifacts.findLast(
    (a) =>
      a.data.request_id === requestId &&
      a.content.kind === "design_check" &&
      s.stageRuns.some((r) => r.data.stage_run_id === a.data.stage_run_id && r.data.status !== "failed"),
  );
}
export function place(thread: Thread, old: Item[] | null, current: Item[] | null): DesignThreadView["place"] {
  const base = { threadId: thread.id, targetId: null, candidates: [] as string[] };
  if (!old || !current) return { ...base, state: "check" };
  if (current.some((v) => v.kind === thread.targetKind && v.id === thread.targetId))
    return { ...base, state: "same", targetId: thread.targetId };
  const prior = old.find((v) => v.kind === thread.targetKind && v.id === thread.targetId);
  const candidates =
    thread.targetKind === "component" && prior?.file
      ? current
          .filter(
            (v) =>
              v.kind === "component" &&
              v.file === prior.file &&
              !old.some((o) => o.kind === v.kind && o.id === v.id),
          )
          .map((v) => v.id)
      : [];
  return candidates.length === 1
    ? { ...base, state: "renamed", targetId: candidates[0] }
    : { ...base, state: "check", candidates };
}
