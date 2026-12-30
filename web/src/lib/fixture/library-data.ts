import { registry as workflowRegistry } from "../registry";
import type { components } from "../../generated/api";
import { canonical, etag } from "./state";

import type { OutsidePackage } from "../library-outside";

type Schema = components["schemas"];
export type FixtureRelease = {
  detail: Schema["ReleaseDetail"];
  createdAt: string;
  approvedAt: string | null;
};
export type FixtureDecision = { reason: "rights" | "outdated"; revision: number };
export type FixtureLibraryState = {
  releases: FixtureRelease[];
  decisions: Record<string, FixtureDecision>;
  bindings: Record<string, Schema["BindingView"]>;
  commands: Record<string, { fingerprint: string; result: object }>;
  outside?: Record<string, { state: "open" | "set_aside"; reason: string | null; revision: number }>;
};
const uses = (keys: string[]) =>
  keys.map((requestKey) => ({
    projectId: "fixture-workspace",
    projectName: "Notes",
    requestId: requestKey,
    requestKey,
  }));
const notes = [{ projectId: "fixture-workspace", projectName: "Notes" }];
export const outsideSeed: Omit<OutsidePackage, "etag">[] = [
  {
    ecosystem: "npm",
    name: "date-fns",
    purpose: "Format due dates in the notes list",
    firstAt: "2026-12-21T03:00:00Z",
    uses: uses(["REQ-082", "REQ-079"]),
    usesTotal: 2,
    projects: notes,
    state: "open",
    reason: null,
    revision: 0,
  },
  {
    ecosystem: "pypi",
    name: "python-slugify",
    purpose: "Build a readable address for each note",
    firstAt: "2026-12-23T08:30:00Z",
    uses: uses(["REQ-081"]),
    usesTotal: 1,
    projects: notes,
    state: "open",
    reason: null,
    revision: 0,
  },
  {
    ecosystem: "npm",
    name: "left-pad",
    purpose: "Pad numbers in a report",
    firstAt: "2026-12-18T02:00:00Z",
    uses: uses(["REQ-078"]),
    usesTotal: 1,
    projects: notes,
    state: "set_aside",
    reason: "One line of code is enough",
    revision: 1,
  },
  {
    ecosystem: "npm",
    name: "nanoid",
    purpose: null,
    firstAt: null,
    uses: [],
    usesTotal: 0,
    projects: notes,
    state: "existing",
    reason: null,
    revision: 0,
  },
];
const at = "2026-12-27T00:00:00Z";
const hex = (n: number) => n.toString(16).padStart(64, "0");
const sharedSource = hex(500);
const rightsSource = hex(501);
const outdatedSource = hex(502);
const stacks: Schema["StackView"][] = [
  { id: "typescript", supports: { typescript: "5.9", node: "22" } },
  { id: "react", supports: { react: "19", typescript: "5.9" } },
  { id: "nodejs", supports: { node: "22" } },
];
const snippets: { kind: Schema["ItemView"]["kind"]; content: string }[] = [
  { kind: "rule", content: "### Biên JSON\nNhận unknown, kiểm từng trường trước khi tạo User." },
  { kind: "review", content: "# Review TypeScript\n\n- Phân biệt false, 0, null và thiếu?" },
  {
    kind: "check",
    content: JSON.stringify({ tool: "eslint", mode: "advisory", rule_ids: ["typescript-json-border"] }),
  },
  {
    kind: "syntax",
    content: "# Cú pháp\n\nGiữ literal khi kiểm cấu hình.\n```ts\nconst mode = 'fast';\n```",
  },
  { kind: "structure", content: "# Cấu trúc\nFile mới dùng kebab-case." },
  {
    kind: "file_template",
    content: JSON.stringify({
      kind: "parser",
      path_pattern: "src/{{name}}-parser.ts",
      placeholders: ["name"],
      content: "export function parse(input) { return input; }",
    }),
  },
  { kind: "test_template", content: "import test from 'node:test';" },
  {
    kind: "case",
    content: JSON.stringify({
      case: {
        title: "Kích thước trang",
        symptom: "Dùng kích thước mặc định.",
        cause: "Đọc trước khi gán.",
        fix: "Gán trước khi đọc.",
        prevention: "Kiểm cấu hình.",
        before: { "page.ts": "const size = configured;" },
        after: { "page.ts": "const size = settings.size;" },
      },
    }),
  },
];
function release(index: number): FixtureRelease {
  const number = 51 - index;
  const state = index < 2 || index === 4 || index === 5 ? "approved" : index === 2 ? "verified" : "draft";
  const source = index === 4 ? rightsSource : index === 5 ? outdatedSource : sharedSource;
  const items: Schema["ItemView"][] = snippets.map(({ kind, content }, i) => ({
    id: i === 0 ? "shared-rule" : `${kind}-${i}`,
    stack: "typescript",
    kind,
    digest: hex(1000 + i),
    state: index === 3 && kind === "check" ? "unproven" : "usable",
    content,
    receiptDigest: index === 3 && kind === "check" ? null : hex(2000 + i),
    sources: [
      {
        repository: "aegisflow",
        path: `library/stacks/typescript/${["rules.md", "review.md", "checks.json", "syntax.md", "structure.md", "templates/parser.json", "test-template.test.mjs", "cases/01.json"][i]}`,
        anchor: null,
        author: null,
        license: null,
        digest: index === 1 && i === 0 ? hex(503) : source,
        parentDigest: index === 1 && i === 0 ? source : null,
        revokedReason: null,
        revokedRevision: null,
      },
    ],
  }));
  items.push({
    id: "react-record-state",
    stack: "react",
    kind: "rule",
    digest: hex(1100),
    state: "usable",
    content: "Dùng key theo ID bản ghi để khởi tạo editor mới khi đổi bản ghi.",
    receiptDigest: hex(2100),
    sources: [
      {
        repository: "aegisflow",
        path: "library/stacks/react/rules.md",
        anchor: null,
        author: null,
        license: null,
        digest: source,
        parentDigest: null,
        revokedReason: null,
        revokedRevision: null,
      },
    ],
  });
  return {
    detail: { digest: hex(number), version: `r${number}`, state, revision: 1, stacks, items },
    createdAt: at,
    approvedAt: state === "approved" ? at : null,
  };
}
const scope: Schema["LibraryScope-Input"] = {
  path: ".",
  stack_id: "typescript",
  versions: { typescript: "5.9.3" },
};
const binding: Schema["LibraryBinding"] = {
  scopes: [scope],
  revision: 1,
  confirmed_by: "owner",
  confirmed_at: at,
};
const proposal: Schema["ProposalView"] = {
  entries: [{ ...scope, unknown: {}, reason: null }],
  omitted: 0,
  baseSha: "a".repeat(40),
  scannedAt: at,
};
const seed: FixtureLibraryState = {
  releases: Array.from({ length: 51 }, (_, i) => release(i)),
  decisions: {
    [rightsSource]: { reason: "rights", revision: 1 },
    [outdatedSource]: { reason: "outdated", revision: 1 },
  },
  bindings: {
    "fixture-workspace": { binding, proposal, proposalDiffers: false, stacks },
    "fixture-sandbox": {
      binding,
      proposal: { ...proposal, entries: [{ ...proposal.entries[0], path: "apps/web" }] },
      proposalDiffers: true,
      stacks,
    },
    "fixture-reading": { binding: null, proposal, proposalDiffers: false, stacks },
    "fixture-no-repository": { binding: null, proposal: null, proposalDiffers: false, stacks },
  },
  commands: {},
};
export const librarySeed = {
  ...seed,
  sharedSource,
  installedDigest: hex(999),
  installedItems: release(2).detail.items,
};

export function visible(state: FixtureLibraryState, release: FixtureRelease): Schema["ReleaseDetail"] {
  const result = structuredClone(release.detail);
  for (const item of result.items) {
    const decisions = (item.sources ?? [])
      .flatMap((s) =>
        [s.digest, s.parentDigest].map((digest) => (digest ? state.decisions[digest] : undefined)),
      )
      .filter((d) => d !== undefined);
    const decision = decisions.find((d) => d.reason === "rights") ?? decisions[0];
    if (!decision) continue;
    item.state = decision.reason === "rights" ? "revoked_rights" : "revoked_outdated";
    if (decision.reason === "rights") {
      item.sources = null;
      item.content = null;
    } else
      item.sources =
        item.sources?.map((s) =>
          s.digest && state.decisions[s.digest]
            ? {
                ...s,
                revokedReason: state.decisions[s.digest].reason,
                revokedRevision: state.decisions[s.digest].revision,
              }
            : s,
        ) ?? null;
  }
  return result;
}
export const releaseTag = (detail: Schema["ReleaseDetail"]) => etag(canonical(detail), detail.revision);
export const releaseValue = (release: FixtureRelease): Schema["ReleaseRecorded"]["value"] => ({
  digest: release.detail.digest,
  version: release.detail.version,
  state: release.detail.state,
  revision: release.detail.revision,
  unproven: release.detail.items.filter((item) => item.state === "unproven").map((item) => item.id),
  rights: [],
  outdated: [],
});

export const fixtureLibraryReleases: {
  digest: string;
  version: string;
  state: Schema["ReleaseDetail"]["state"];
  reason: string | null;
  stacks: string[];
}[] = librarySeed.releases.map((release) => {
  const detail = visible(librarySeed, release);
  return {
    digest: detail.digest,
    version: detail.version,
    state: detail.state,
    reason: detail.items.some((i) => i.state === "revoked_rights")
      ? "rights"
      : detail.items.some((i) => i.state === "revoked_outdated")
        ? "outdated"
        : null,
    stacks: detail.stacks.map((s) => s.id),
  };
});

const roleKinds: Record<string, Schema["LibraryStagePolicy"]["kinds"]> = {
  planner: ["rule", "structure", "check", "test_template", "file_template"],
  tester: ["rule", "syntax", "test_template"],
  developer: ["rule", "syntax", "test_template", "file_template"],
  reviewer: ["rule", "review", "check"],
};
/** Bảng mặc định như máy chủ dựng từ registry quy trình. */
export const defaultLibraryStages: Schema["LibraryStagePolicy"][] = Object.entries(
  workflowRegistry.stages,
).flatMap(([id, stage]) => {
  const kinds =
    stage.kind === "llm"
      ? roleKinds[stage.role]
      : stage.kind === "deterministic" && stage.outputs.some((o) => o.name === "verify")
        ? (["check"] as Schema["LibraryStagePolicy"]["kinds"])
        : undefined;
  return kinds
    ? [{ stage_id: id, kinds, foundation_tokens: 1200, stack_tokens: 3000, total_tokens: 10000 }]
    : [];
});
