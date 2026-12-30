import { expect, it } from "vitest";
import { codeLabel } from "@/lib/code-labels";

it("translates real codes and preserves unknown ones", () => {
  expect(codeLabel("extra_attempt.browser_qa", "en")).toBe("Extra attempt: browser check");
  expect(codeLabel("retry_limit", "vi")).toBe("Hết lượt thử");
  expect(codeLabel("unknown_outcome", "en")).toContain("next check");
  expect(codeLabel("github.token.check", "en")).toBe("Check GitHub token");
  expect(codeLabel("unrecognised", "en")).toBe("unrecognised");
  expect(codeLabel("small-change", "en")).toBe("Small change");
});
