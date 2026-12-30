import type { Verify } from "@/generated/contracts";
import type { ContextAttempt } from "../studio-client";
import { fixtureLibraryReleases } from "./agent-drafts";

const item: ContextAttempt["library"][number] = {
  id: "typescript-exhaustive-union",
  kind: "rule",
  digest: "e".repeat(64),
  releaseDigest: fixtureLibraryReleases[0].digest,
  version: "r1",
  scopes: [{ path: ".", stack_id: "typescript", versions: { typescript: "5.9.3" } }],
  tokens: 120,
  revokedRights: false,
  outdated: false,
};
export function libraryTrace(generation: number): Pick<ContextAttempt, "library" | "libraryOmitted"> {
  return generation === 1
    ? { library: [item], libraryOmitted: [{ id: "typescript-template-service", reason: "budget" }] }
    : { library: [{ ...item, revokedRights: true }], libraryOmitted: [] };
}
export const libraryVerify: Pick<Verify, "library" | "library_omitted"> = {
  library: [
    {
      id: "typescript-check-initialized-binding",
      mode: "advisory",
      state: "passed",
      findings: [],
      omitted: 0,
    },
    {
      id: "typescript-check-finally-completion",
      mode: "advisory",
      state: "failed",
      findings: [{ path: "src/example.ts", line: 1, rule: "no-unsafe-finally", new: true }],
      omitted: 0,
    },
    {
      id: "typescript-check-exhaustive-union",
      mode: "advisory",
      state: "sample_only",
      findings: [],
      omitted: 0,
    },
    { id: "react-check-exhaustive-deps", mode: "advisory", state: "tool_missing", findings: [], omitted: 0 },
  ],
  library_omitted: [{ id: "react-check-rules-of-hooks", reason: "budget" }],
};
