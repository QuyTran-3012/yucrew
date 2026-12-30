import { describe, expect, it } from "vitest";
import { mergeReasonSentences, mergeReasonText, mergeStatusSentence } from "./merge-status";

describe("merge status copy", () => {
  it("has a sentence for each merge state", () => {
    expect(mergeStatusSentence("waiting", "en")).toContain("GitHub");
    expect(mergeStatusSentence("merged", "vi")).toContain("được hợp nhất");
  });
  it("keeps both language tables complete and neutral for unknown codes", () => {
    for (const sentences of Object.values(mergeReasonSentences)) {
      expect(sentences[0].length).toBeGreaterThan(0);
      expect(sentences[1].length).toBeGreaterThan(0);
    }
    // Mã mà backend phát ra (pr_watch, protection, merge_state, merge_cycle, close_cycle).
    const emitted =
      "merge_off restore_not_rehearsed protection_unreadable protection_missing protection_bypassable merge_queue_unsupported branch_not_strict required_suites branch_up_to_date match_head_commit protected_branch base_moved head_changed base_branch_changed repository_changed repository_unavailable pull_changed pull_closed pull_merged merge_failed refused forbidden unknown_outcome";
    expect(emitted.split(" ").filter((code) => !(code in mergeReasonSentences))).toEqual([]);
    expect(mergeReasonText("check_status:pending", "en")).toContain("check_status:pending");
    expect(mergeReasonText("new_code", "vi")).toContain("new_code");
  });
});
