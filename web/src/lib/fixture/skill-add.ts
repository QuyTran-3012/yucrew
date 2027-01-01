import type { Candidate, SkillAddClient, SkillSearch, Ticket } from "../skill-add";
import type { Storage } from "./storage";
const codes = [
  "link_not_supported",
  "not_found",
  "private_repository",
  "too_large",
  "rate_limited",
  "network_error",
  "nothing_found",
  "no_account",
  "budget",
  "ticket_invalid",
  "skill_limit",
  "dangerous",
  "same_name",
  "mcp_not_supported",
  "stale_revision",
  "cancelled",
];
export function skillAddFixture(storage: Storage, owner: boolean): SkillAddClient {
  const storageKey = "aegisflow-skill-searches";
  const load = (): SkillSearch[] => {
    try {
      return JSON.parse(storage.getItem(storageKey) ?? "[]");
    } catch {
      return [];
    }
  };
  const save = (items: SkillSearch[]) => storage.setItem(storageKey, JSON.stringify(items));
  const ensure = () => {
    if (!owner) throw new Error("not_allowed");
  };
  const get = (id: string) => {
    ensure();
    const item = load().find((s) => s.id === id);
    if (!item) throw new Error("not_found");
    return item;
  };
  const update = (item: SkillSearch) => save([item, ...load().filter((s) => s.id !== item.id)]);
  const candidate = (name: string, kind: Candidate["kind"] = "skill", recommended = false): Candidate => ({
    id: name,
    kind,
    name,
    summary: `Practical guidance for using ${name} in your project.`,
    source: {
      url: `https://github.com/example/${name}`,
      owner: "example",
      repo: name,
      path: "SKILL.md",
      commit: "1234567",
      official: false,
    },
    stars: 4200,
    license: "MIT",
    updatedAt: "2026-12-01T00:00:00Z",
    bytes: 1200,
    recommended,
  });
  const ticket = (c: Candidate): Ticket => ({
    candidateId: c.id,
    kind: c.kind,
    verdict: c.name.includes("dangerous") ? "avoid" : "use",
    reason: c.name.includes("dangerous")
      ? "Unsafe instructions detected."
      : "This skill offers practical guidance for the selected work.",
    stages: [],
    outsideStages: null,
    when: [],
    overlaps: [],
    findings: c.name.includes("dangerous")
      ? [{ code: "script", severity: "danger", file: "SKILL.md", line: 1 }]
      : [],
    dangerous: c.name.includes("dangerous"),
    parts: c.kind === "plugin" ? [{ kind: "hook", name: "hook", used: false }] : [],
  });
  return {
    async skillSearches() {
      if (!owner) return { kind: "not_allowed" };
      return { kind: "done", items: load().slice(0, 10) };
    },
    async createSkillSearch(input, key) {
      ensure();
      const existing = load().find((s) => s.id === key);
      if (existing) return { searchId: existing.id };
      const text = input.kind === "link" ? input.url : input.text;
      const code = codes.find((c) => text.includes(`error:${c}`)) ?? null;
      const kind = text.includes("plugin") ? "plugin" : text.includes("mcp") ? "mcp" : "skill";
      const candidates =
        input.kind === "need"
          ? [
              candidate("vue-testing-skill", "skill", true),
              candidate("vue-best-practices"),
              candidate("frontend-test-kit"),
            ]
          : [
              candidate(
                text.includes("dangerous")
                  ? "dangerous-skill"
                  : kind === "skill"
                    ? "vue-testing-skill"
                    : `example-${kind}`,
                kind,
                true,
              ),
            ];
      const item: SkillSearch = {
        id: key,
        input,
        state: code ? "failed" : "ready",
        code,
        createdAt: new Date().toISOString(),
        candidates: code ? [] : candidates,
        ticket: null,
        community: { state: "idle", code: null, items: [] },
        account: null,
        revision: 1,
        etag: '"1"',
      };
      update(item);
      return { searchId: item.id };
    },
    async skillSearch(id) {
      return get(id);
    },
    async readSkillSearch(id, candidateId, etag) {
      const s = get(id);
      if (s.etag !== etag) throw new Error("stale_revision");
      const c = s.candidates.find((x) => x.id === candidateId);
      if (!c) throw new Error("not_found");
      update({
        ...s,
        ticket: ticket(c),
        community: { state: "idle", code: null, items: [] },
        revision: s.revision + 1,
        etag: `"${s.revision + 1}"`,
      });
    },
    async communitySkillSearch(id, etag) {
      const s = get(id);
      if (s.etag !== etag) throw new Error("stale_revision");
      update({
        ...s,
        community: { state: "ready", code: null, items: [] },
        revision: s.revision + 1,
        etag: `"${s.revision + 1}"`,
      });
    },
    async cancelCommunitySkillSearch(id, etag) {
      const s = get(id);
      if (s.etag !== etag) throw new Error("stale_revision");
      update({
        ...s,
        community: { state: "idle", code: null, items: [] },
        revision: s.revision + 1,
        etag: `"${s.revision + 1}"`,
      });
    },
    async cancelSkillSearch(id, etag) {
      const s = get(id);
      if (s.etag !== etag) throw new Error("stale_revision");
      update({
        ...s,
        state: "cancelled",
        code: "cancelled",
        revision: s.revision + 1,
        etag: `"${s.revision + 1}"`,
      });
    },
    async previewSkillSearch(id, selection) {
      get(id);
      const projects = selection.target.projects;
      const ids =
        projects === "all"
          ? [null]
          : selection.target.place === "repository"
            ? selection.target.projects.map((p) => p.projectId)
            : (projects as string[]);
      return {
        perStage: selection.stages.flatMap((stage) =>
          ids.map((projectId) => ({ stage, projectId, now: 2, after: 3, limit: 10 as const, leftOut: [] })),
        ),
        blocked: [],
        pullRequests: selection.target.place === "repository" ? selection.target.projects.length : 0,
      };
    },
    async addSkillSearch(id, selection, etag) {
      const s = get(id);
      if (s.etag !== etag) throw new Error("stale_revision");
      if (s.ticket?.dangerous) throw new Error("dangerous");
      if (s.ticket?.kind === "mcp") return { result: "proposal" };
      if (selection.asDraft) return { result: "draft", draftId: id };
      if (selection.target.place === "repository")
        return {
          result: "pull_requests",
          items: selection.target.projects.map((p) => ({
            projectId: p.projectId,
            url: null,
            state: "queued" as const,
            code: null,
          })),
        };
      const candidate = s.candidates.find((c) => c.id === s.ticket?.candidateId);
      if (!candidate) throw new Error("not_found");
      const additions = JSON.parse(storage.getItem("aegisflow-added-skills") ?? "[]");
      storage.setItem(
        "aegisflow-added-skills",
        JSON.stringify([
          ...additions.filter((x: { name: string }) => x.name !== candidate.name),
          { name: candidate.name, summary: candidate.summary, selection },
        ]),
      );
      return { result: "added", skill: candidate.name };
    },
    async skillFolders() {
      ensure();
      return { folders: [{ path: "", label: "Root" }] };
    },
  };
}
