import type {
  KnowledgeAction,
  KnowledgeClient,
  KnowledgeItem,
  KnowledgeResult,
  KnowledgeVersion,
} from "../studio-client";
import { fixtureProposals, knowledgeSeed, type FixtureSource, type FixtureVersion } from "./knowledge-data";
import { canonical, digest, etag } from "./state";
import type { Storage } from "./storage";

const KEY = "aegisflow-fixture-knowledge";
type Stored = {
  sources: FixtureSource[];
  commands: Record<string, { body: string; result: KnowledgeResult }>;
};
type Options = { storage: Storage; online(): boolean };

const hash = (v: FixtureVersion) => digest([v.title, v.tags, v.body]);
const ref = (v: FixtureVersion) => ({ versionId: v.id, number: v.number, digest: hash(v) });
const summary = (v: FixtureVersion) => ({
  ...ref(v),
  revision: v.revision,
  status: v.status,
  title: v.title,
  holdReason: v.holdReason,
  createdAt: v.createdAt,
});
function item(source: FixtureSource): KnowledgeItem {
  const newest = source.versions[0];
  const served = source.versions.find((v) => v.id === source.servedId);
  const { createdAt, ...rest } = summary(newest);
  void createdAt;
  return {
    sourceId: source.id,
    projectId: source.projectId,
    kind: source.kind,
    stacks: source.stacks,
    versionRange: null,
    revision: source.revision,
    revokedReason: source.revokedReason,
    served: served ? ref(served) : null,
    newest: rest,
  };
}
/** So dòng đơn giản: phần đầu và cuối giống nhau, giữa là bỏ rồi thêm. */
function hunks(old: string, next: string): NonNullable<KnowledgeVersion["parentDiff"]> {
  if (old === next) return [];
  const a = old.split("\n");
  const b = next.split("\n");
  let start = 0;
  while (start < a.length && a[start] === b[start]) start++;
  let end = 0;
  while (end < a.length - start && end < b.length - start && a.at(-1 - end) === b.at(-1 - end)) end++;
  const lines = [
    ...a.slice(0, start).map((text) => ({ kind: "same" as const, text })),
    ...a.slice(start, a.length - end).map((text) => ({ kind: "removed" as const, text })),
    ...b.slice(start, b.length - end).map((text) => ({ kind: "added" as const, text })),
    ...a.slice(a.length - end).map((text) => ({ kind: "same" as const, text })),
  ];
  return [{ oldStart: 1, newStart: 1, lines }];
}

export function knowledgeFixture(options: Options) {
  const read = (): Stored => {
    try {
      const saved = JSON.parse(options.storage.getItem(KEY) ?? "null");
      if (Array.isArray(saved?.sources)) return saved;
    } catch {}
    return { sources: structuredClone(knowledgeSeed), commands: {} };
  };
  const within = (state: Stored, scope: string | null) => state.sources.filter((s) => s.projectId === scope);
  function find(state: Stored, scope: string | null, versionId: string) {
    for (const source of within(state, scope)) {
      const version = source.versions.find((v) => v.id === versionId);
      if (version) return { source, version };
    }
    return null;
  }

  function apply(state: Stored, input: KnowledgeAction): KnowledgeResult {
    const refused = (code: string): KnowledgeResult => ({ kind: "refused", code });
    const onSource = input.action === "draft" || input.action === "revoke_source";
    const found = onSource
      ? within(state, input.scope)
          .filter((s) => s.id === input.id)
          .map((source) => ({ source, version: source.versions[0] }))[0]
      : find(state, input.scope, input.id);
    if (!found) return refused("missing");
    const { source, version } = found;
    if (input.revision !== (onSource ? source.revision : version.revision)) return { kind: "stale" };
    if (input.digest !== hash(version)) return { kind: "stale" };
    const decide = (
      target: FixtureVersion,
      action: "approve" | "publish" | "revoke",
      revokeReason: "rights" | "outdated" | null = null,
      acceptedUnmeasured = false,
    ) =>
      source.decisions.push({
        versionId: target.id,
        action,
        actorName: "Owner",
        revision: target.revision,
        digest: hash(target),
        revokeReason,
        acceptedUnmeasured,
        time: new Date().toISOString(),
      });
    const recorded = (value: Record<string, unknown> = {}): KnowledgeResult => ({
      kind: "recorded",
      value: { sourceId: source.id, ...value },
    });
    const move = (status: FixtureVersion["status"]) => {
      version.status = status;
      version.revision++;
    };
    if (input.action === "revoke_source") {
      if (source.revokedReason && (input.reason !== "rights" || source.revokedReason === "rights"))
        return refused("revoked");
      for (const target of source.versions)
        if (target.status !== "revoked" || input.reason === "rights") {
          decide(target, "revoke", input.reason);
          target.status = "revoked";
          target.revision++;
        }
      source.revokedReason = input.reason;
      source.servedId = null;
      source.revision++;
      return recorded();
    }
    if (input.action === "revoke_version") {
      decide(version, "revoke", input.reason);
      if (source.servedId === version.id) source.servedId = null;
      move("revoked");
      source.revision++;
      return recorded({ versionId: version.id });
    }
    if (source.revokedReason || version.status === "revoked") return refused("revoked");
    switch (input.action) {
      case "draft": {
        const created: FixtureVersion = {
          ...version,
          id: `${source.id}-v${version.number + 1}`,
          number: version.number + 1,
          revision: 1,
          status: "draft",
          title: input.title,
          tags: input.tags,
          body: input.body,
          parentId: version.id,
          holdReason: null,
          measured: false,
          createdAt: new Date().toISOString(),
        };
        source.versions.unshift(created);
        source.origins.push(
          ...source.origins
            .filter((o) => o.versionId === version.id)
            .map((o) => ({ ...o, versionId: created.id })),
        );
        source.revision++;
        return recorded({ versionId: created.id });
      }
      case "submit":
        if (version.status !== "draft") return refused("not_draft");
        move("pending");
        break;
      case "approve":
        if (version.status !== "pending") return refused("not_pending");
        decide(version, "approve");
        move("approved");
        break;
      case "publish":
        if (version.status !== "approved") return refused("not_approved");
        if (input.sourceRevision !== source.revision) return { kind: "stale" };
        if (!version.measured && !input.acceptUnmeasured) return refused("not_measured");
        if (!source.stacks.length) return refused("index_failed");
        decide(version, "publish", null, !version.measured);
        move("published");
        source.servedId = version.id;
        source.revision++;
        break;
      case "share": {
        const id = `ks-copy-${version.id}`;
        if (state.sources.some((s) => s.id === id)) return refused("already_shared");
        state.sources.unshift({
          ...structuredClone(source),
          id,
          projectId: null,
          kind: "promoted",
          revision: 1,
          servedId: null,
          decisions: [],
          versions: [
            {
              ...version,
              id: `${id}-v1`,
              number: 1,
              revision: 1,
              status: "draft",
              parentId: version.id,
              holdReason: null,
            },
          ],
          origins: source.origins
            .filter((o) => o.versionId === version.id)
            .map((o) => ({ ...o, versionId: `${id}-v1` })),
        });
        break;
      }
    }
    return recorded({ versionId: version.id });
  }

  const client: KnowledgeClient = {
    async knowledgeSources(scope, query = {}) {
      const items = within(read(), scope)
        .map(item)
        .filter(
          (x) =>
            (!query.status || x.newest.status === query.status) &&
            (!query.kind || x.kind === query.kind) &&
            (!query.stack || x.stacks.includes(query.stack)) &&
            (!query.waiting || x.newest.status === "pending" || x.newest.status === "approved"),
        );
      const from = Number(query.cursor ?? 0);
      const limit = query.limit ?? 50;
      return {
        items: items.slice(from, from + limit),
        nextCursor: from + limit < items.length ? String(from + limit) : null,
        retrieval: "off",
      };
    },
    async knowledgeSource(scope, sourceId) {
      const source = within(read(), scope).find((s) => s.id === sourceId);
      if (!source) throw new Error("missing");
      return {
        source: item(source),
        versions: source.versions.map(summary),
        origins: source.origins,
        decisions: source.decisions,
        etag: etag(source.id, source.revision),
      };
    },
    async knowledgeVersion(scope, versionId) {
      const state = read();
      const found = find(state, scope, versionId);
      if (!found) throw new Error("missing");
      const { source, version } = found;
      const all = state.sources.flatMap((s) => s.versions);
      const parent = all.find((v) => v.id === version.parentId);
      const served = source.versions.find((v) => v.id === source.servedId);
      return {
        ...summary(version),
        sourceId: source.id,
        tags: version.tags,
        body: version.body,
        parentId: parent?.id ?? null,
        parentDiff: parent ? hunks(parent.body, version.body) : null,
        servedDiff: served ? hunks(served.body, version.body) : null,
        measurement: version.measured
          ? { state: "measured", runId: "fixture-run", verdict: "passed" }
          : { state: "not_measured", runId: null, verdict: null },
        etag: etag(version.id, version.revision),
      };
    },
    async knowledgeProposals(projectId) {
      return { items: projectId === "fixture-workspace" ? fixtureProposals : [], nextCursor: null };
    },
    async knowledgeCommand(input) {
      if (!options.online()) return { kind: "refused", code: "offline" };
      const state = read();
      const { idempotencyKey, etag: seen, ...rest } = input;
      void seen;
      const body = canonical(rest);
      const prior = state.commands[idempotencyKey];
      if (prior)
        return prior.body === body ? prior.result : { kind: "refused", code: "idempotency_conflict" };
      const result = apply(state, input);
      if (result.kind === "recorded") {
        state.commands[idempotencyKey] = { body, result };
        options.storage.setItem(KEY, JSON.stringify(state));
      }
      return result;
    },
  };
  const waiting = (projectId: string) => {
    const newest = within(read(), projectId).flatMap((s) => s.versions);
    return {
      pending: newest.filter((v) => v.status === "pending").length,
      approved: newest.filter((v) => v.status === "approved").length,
    };
  };
  return { client, waiting };
}
