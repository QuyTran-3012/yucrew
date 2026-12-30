import { describe, expect, it } from "vitest";
import { checkBindings } from "./binding-checks";

const stacks: { id: string; supports: Record<string, string> }[] = [
  { id: "react", supports: { react: "19", typescript: "5.9" } },
  { id: "typescript", supports: { typescript: "5.9" } },
];
const row = (path: string, stack_id = "react", versions: Record<string, string> = {}) => ({
  path,
  stack_id,
  versions,
});

describe("binding checks", () => {
  it("accepts the root, nested folders and unknown versions", () => {
    expect(checkBindings([row("."), row("apps"), row("apps/web", "typescript")], stacks)).toEqual([
      null,
      null,
      null,
    ]);
  });
  it.each(["", "/etc", "../x", "a/../b", "a//b", "a/./b", "a\\b"])("rejects unsafe folder %s", (path) => {
    expect(checkBindings([row(path)], stacks)[0]).toBe("folder");
  });
  it("rejects a duplicate folder and stack, but allows other stacks", () => {
    expect(checkBindings([row("app"), row("app")], stacks)).toEqual(["duplicate", "duplicate"]);
    expect(checkBindings([row("app"), row("app", "typescript")], stacks)).toEqual([null, null]);
  });
  it("rejects unknown stacks, inexact and unsupported versions", () => {
    expect(checkBindings([row(".", "other")], stacks)[0]).toBe("stack");
    expect(checkBindings([row(".", "react", { react: "^19" })], stacks)[0]).toBe("exact");
    expect(checkBindings([row(".", "react", { react: "18.2" })], stacks)[0]).toBe("unsupported");
    expect(checkBindings([row(".", "react", { react: "19.2" })], stacks)[0]).toBeNull();
  });
  it("rejects conflicting technology versions in the same folder", () => {
    expect(
      checkBindings(
        [row("app", "react", { typescript: "5.9.1" }), row("app", "typescript", { typescript: "5.9.2" })],
        stacks,
      ),
    ).toEqual(["versionConflict", "versionConflict"]);
  });
});
