import type { Criterion, Result } from "@/generated/contracts";
import type { RequestView, StudioSnapshot } from "../../studio-client";
import { latestArtifact } from "../artifacts";
export function criterionResult(s: StudioSnapshot, r: RequestView, criterion: Criterion): Result {
  const v = latestArtifact(s, r, "verify");
  if (v?.content.kind !== "verify" || !v.content.value.passed) return "fail";
  switch (criterion.how_to_check) {
    case "test":
      return v.content.value.suites.some(
        (suite) =>
          suite.id === criterion.test?.suite &&
          suite.test_ids.includes(criterion.test.test_id) &&
          suite.failed === 0,
      )
        ? "pass"
        : "unverified";
    case "metric": {
      const qa = latestArtifact(s, r, "browser_qa");
      if (r.flags.touches_ui)
        return qa?.content.kind === "browser_qa"
          ? (qa.content.value.criteria.find((c) => c.id === criterion.id)?.result ?? "unverified")
          : "unverified";
      return v.content.value.suites.some(
        (suite) => suite.id === "layout-check" && suite.executed > 0 && suite.failed === 0,
      )
        ? "pass"
        : "unverified";
    }
    case "manual":
      return criterion.manual?.authorized_actor === "owner" && criterion.manual.observation.trim()
        ? "pass"
        : "unverified";
  }
}
