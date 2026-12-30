import { describe, expect, it } from "vitest";
import { Adapter } from "./adapter";

describe("{{integration}} adapter", () => {
  it("exposes its integration name and connects", async () => {
    const adapter = new Adapter();
    expect(adapter.name).toBe("{{integration}}");
    await expect(adapter.connect()).resolves.toBe(true);
  });
});
