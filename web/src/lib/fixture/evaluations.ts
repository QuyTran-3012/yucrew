import type { EvaluationClient } from "../studio-client";
import {
  at,
  fixtureCases,
  fixtureRelease,
  fixtureSubjects,
  measured,
  none,
  result,
} from "./evaluations-data";
import type { Storage } from "./storage";

export { fixtureCases, fixtureRelease, fixtureSubjects };
const KEY = "aegisflow-fixture-evaluation";

type Stored = {
  history: {
    revision: number;
    action: "activate" | "rollback";
    version: string;
    reason: string;
    time: string;
  }[];
};
const seed: Stored = {
  history: [
    {
      revision: 2,
      action: "activate",
      version: fixtureSubjects.installed.version,
      reason: "New prompts",
      time: at,
    },
    {
      revision: 1,
      action: "activate",
      version: fixtureSubjects.previous.version,
      reason: "First release",
      time: at,
    },
  ],
};

type Options = {
  storage: Storage;
  online(): boolean;
  fault?: { drop?: boolean };
};

export function evaluationFixture(options: Options): EvaluationClient {
  const read = (): Stored => {
    try {
      return JSON.parse(options.storage.getItem(KEY) ?? "null") ?? structuredClone(seed);
    } catch {
      return structuredClone(seed);
    }
  };
  const known = Object.values(fixtureSubjects);
  const byVersion = (version: string) => known.find((item) => item.version === version)!;
  return {
    async viewerKind() {
      return "owner";
    },
    async evaluationCases() {
      return structuredClone(fixtureCases);
    },
    async evaluationCase(id, version) {
      const found = fixtureCases.find((item) => item.id === id && item.version === version);
      if (!found) throw new Error("evaluation_unavailable");
      const history = (["contract", "simulated", "live"] as const).flatMap((kind) => {
        const value = found.results[kind];
        if (!value) return [];
        const stage = {
          stage: "review",
          verdict: value.verdict,
          blockingFacts: value.blockingFacts,
          lower: value.lower.value ?? 0,
          upper: value.upper.value ?? 0,
        };
        return [{ evidenceKind: kind, result: value, stages: found.split === "holdout" ? [] : [stage] }];
      });
      return structuredClone({ case: found, history, nextCursor: null });
    },
    async evaluationComparison(left, right) {
      return {
        left,
        right,
        contract: [
          {
            id: "intake-accept",
            version: "1",
            split: "train" as const,
            left: result("passed", 100, 100),
            right: result("passed", 100, 100),
            tokenDifference: measured(-150),
            exclusionReasons: [],
            better: true,
          },
        ],
        simulated: [
          {
            id: "gate-pr-stale",
            version: "1",
            split: "train" as const,
            left: null,
            right: result("blocked", 98, 98, ["stale_head"]),
            tokenDifference: none,
            exclusionReasons: ["left:missing"],
            better: false,
          },
        ],
        live: [],
      };
    },
    async officeComparison() {
      const group = Object.fromEntries(
        [
          "planned",
          "compared",
          "succeeded",
          "successRate",
          "firstPassRate",
          "medianRepairRounds",
          "medianTokensPerCase",
          "p90TokensPerCase",
          "totalTokens",
          "tokensPerSuccess",
          "missingUsageShare",
          "missingCacheShare",
          "medianActiveSeconds",
          "medianWaitingSeconds",
        ].map((name) => [name, none]),
      ) as import("../studio-client").OfficeComparisonView["overall"]["aegisflow"];
      const workflow = (name: string) => ({
        workflow: name,
        aegisflow: group,
        aiOffice: group,
        verdict: "inconclusive" as const,
        reasons: ["not_measured"],
      });
      return {
        state: "not_measured",
        recordedAt: null,
        overall: workflow("overall"),
        workflows: ["feature", "bugfix", "refactor"].map(workflow),
        history: [],
        sharedTokens: none,
        conflictingRuns: none,
      };
    },
    async releaseView() {
      return structuredClone(fixtureRelease);
    },
    async evaluationVersion() {
      const state = read();
      const revision = state.history[0]?.revision ?? 0;
      return {
        revision,
        etag: `"fixture-evaluation-${revision}"`,
        active: state.history[0] ? byVersion(state.history[0].version) : null,
        installed: fixtureSubjects.installed,
        known,
        history: state.history.map((item) => ({
          revision: item.revision,
          subject: byVersion(item.version),
          action: item.action,
          profile: "linux",
          reason: item.reason,
          actorName: "Owner",
          receiptIds: ["fixture-receipt"],
          runIds: ["fixture-run"],
          time: item.time,
        })),
        nextCursor: null,
      };
    },
  };
}
