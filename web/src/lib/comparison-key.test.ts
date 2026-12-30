import { expect, it } from "vitest";
import { comparisonName, parseComparisonKey } from "./comparison-key";

it("reads the six encoded parts, also with separators inside a part", () => {
  const key = ["/a|b/50%", "empty", "390x844", "vi", "dark", "v1"].map(encodeURIComponent).join("|");
  expect(parseComparisonKey(key)).toEqual({
    route: "/a|b/50%",
    state: "empty",
    viewport: "390x844",
    locale: "vi",
    theme: "dark",
    fixtureVersion: "v1",
  });
  expect(comparisonName(key)).toBe("/a|b/50% · empty · 390x844 · vi · dark");
});

it.each(["", "/notes:ready:1440", "a|b|c|d|e", "a|b|c|d|e|f|g", "%zz|b|c|d|e|f", "a||c|d|e|f"])(
  "keeps an unreadable key as text: %s",
  (key) => {
    expect(parseComparisonKey(key)).toBeNull();
    expect(comparisonName(key)).toBe(key);
  },
);
