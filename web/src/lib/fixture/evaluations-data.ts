import type { EvaluationCase, EvaluationResultView, ReleaseView, SubjectView } from "../studio-client";

export const at = "2026-12-22T09:00:00Z";
export const hex = (seed: string) => seed.repeat(64).slice(0, 64);
export const none = { state: "not_measured", value: null } as const;
export const measured = (value: number) => ({ state: "measured", value }) as const;

function subject(seed: string, prompts: string, model: string): SubjectView {
  return {
    version: hex(seed),
    configuration: hex(`${seed}1`),
    prompts: hex(prompts),
    skills: hex("5"),
    compiler: hex("c"),
    extractor: "1",
    models: [
      { cli: "claude", tier: "strong", model },
      { cli: "codex", tier: "cheap", model: null },
    ],
  };
}
export const fixtureSubjects = {
  previous: subject("a", "1", "claude-fixture-1"),
  installed: subject("b", "2", "claude-fixture-2"),
};

export function result(
  verdict: EvaluationResultView["verdict"],
  lower: number | null,
  upper: number | null,
  facts: string[] = [],
): EvaluationResultView {
  return {
    subjectVersion: fixtureSubjects.installed.version,
    caseDigest: hex("d"),
    verdict,
    blockingFacts: facts,
    lower: lower === null ? none : measured(lower),
    upper: upper === null ? none : measured(upper),
    tokens: lower === null ? none : measured(1200),
    recordedAt: at,
  };
}
function evalCase(id: string, workflow: string, results: Partial<EvaluationCase["results"]>): EvaluationCase {
  return {
    id,
    version: "1",
    split: "train",
    digest: hex("d"),
    evidenceKind: "contract",
    stage: "review",
    workflow,
    category: "accept",
    description: `Fixture case ${id}`,
    results: { contract: null, simulated: null, live: null, ...results },
  };
}
export const fixtureCases: EvaluationCase[] = [
  evalCase("intake-accept", "feature", { contract: result("passed", 100, 100) }),
  evalCase("gate-pr-stale", "feature", {
    contract: result("passed", 100, 100),
    simulated: result("blocked", 98, 98, ["stale_head"]),
  }),
  evalCase("implement-scope", "bugfix", { simulated: result("incomplete", 60, 85) }),
  evalCase("plan-coverage", "refactor", {}),
  {
    ...evalCase("sealed-01", "feature", { contract: result("failed", 40, 40) }),
    split: "holdout",
    evidenceKind: "contract",
    stage: null,
    workflow: null,
    category: null,
    description: null,
  },
];

const names = (values: [string, "met" | "not_met" | "not_measured", string | null][]) =>
  values.map(([name, state, reason]) => ({ name, state, reason }));
const codes = [...[1, 2, 3, 4].map((n) => `P0-${n}`), ...[1, 2, 3, 4, 5, 6, 7, 8, 9].map((n) => `P1-${n}`)];
export const fixtureRelease: ReleaseView = {
  profile: "linux",
  commit: "0123456789abcdef0123456789abcdef01234567",
  imageDigest: `sha256:${hex("e")}`,
  clis: { claude: "2.0.0", codex: "0.160.0" },
  dependencies: names([
    ["K10", "met", null],
    ["K11", "met", null],
    ["K12", "not_met", "not_merged"],
    ["K13", "not_measured", "missing"],
  ]),
  evidence: codes.map((code, index) => {
    const state = index === 1 ? "not_met" : index === 2 ? "not_measured" : "met";
    const reason = index === 1 ? "skipped" : index === 2 ? "missing" : null;
    return {
      code,
      situation: `Fixture situation for ${code}`,
      state,
      reason: null,
      tests: [{ suite: "pytest", id: `backend/tests/fixture/test_${index}.py::test_case`, state, reason }],
    };
  }),
  capabilities: names([
    ["workflows", "met", null],
    ["preview", "not_met", "not_approved"],
    ["codex", "not_measured", "missing"],
  ]),
  missing: [
    "dependency:K12",
    "dependency:K13",
    "evidence:P0-2",
    "evidence:P0-3",
    "capability:preview",
    "capability:codex",
  ],
  allowed: false,
};
