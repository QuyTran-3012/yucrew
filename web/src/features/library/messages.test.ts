import { expect, it } from "vitest";
import { messages } from "./messages";
it("keeps both languages in sync", () => {
  expect(Object.keys(messages.en).sort()).toEqual(Object.keys(messages.vi).sort());
});
