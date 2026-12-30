import { expect, it } from "vitest";
import { safePath } from "./safe-path";
it("rejects unsafe return paths", () => {
  for (const value of ["//host", "/\\host", "https://host", "javascript:alert(1)", "/a\nb", "/login"])
    expect(safePath(value)).toBe("/overview");
  expect(safePath("/requests?tab=open")).toBe("/requests?tab=open");
});
