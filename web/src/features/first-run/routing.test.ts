import { describe, expect, it } from "vitest";
import type { FirstRunView } from "@/lib/studio-client";
import { shouldOpenFirstRun } from "./routing";

const view = (mode: FirstRunView["mode"], closed: boolean): FirstRunView => ({
  mode,
  closed,
  recoveryConfirmed: false,
  recoveryReminder: true,
  skippedSteps: [],
  dailyTokenLimit: 2000000,
  revision: 0,
  etag: '"first-run-0"',
  steps: [],
});

describe("first run redirect", () => {
  it("opens once for an owner who has not chosen a mode", () => {
    expect(shouldOpenFirstRun("/overview", view(null, false), false)).toBe(true);
    expect(shouldOpenFirstRun("/overview", null, false)).toBe(false);
  });
  it("does not redirect from the guide itself, after a mode choice, after close, or twice", () => {
    expect(shouldOpenFirstRun("/first-run", view(null, false), false)).toBe(false);
    expect(shouldOpenFirstRun("/overview", view("trial", false), false)).toBe(false);
    expect(shouldOpenFirstRun("/overview", view(null, true), false)).toBe(false);
    expect(shouldOpenFirstRun("/overview", view(null, false), true)).toBe(false);
  });
});
