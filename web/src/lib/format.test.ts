import { describe, expect, it } from "vitest";
import { formatDateTime, formatDuration, formatRelativeTime, formatTokens, shortSha } from "./format";
describe("formatting", () => {
  it.each([
    [999, "999", "999"],
    [1000, "1k", "1k"],
    [1500, "1.5k", "1,5k"],
    [999499, "999k", "999k"],
    [999950, "1M", "1M"],
    [1200000, "1.2M", "1,2M"],
    [1250000, "1.3M", "1,3M"],
  ])("formats %i", (n, en, vi) => {
    expect(formatTokens(n, "en")).toBe(en);
    expect(formatTokens(n, "vi")).toBe(vi);
  });
  it("handles missing and zero", () => {
    expect(formatTokens(null, "en")).toBe("No data");
    expect(formatTokens(0, "en")).toBe("0");
    expect(shortSha("abcdef123456")).toBe("abcdef1");
  });
  it.each([
    [41000, "41 s"],
    [200000, "3 min 20 s"],
    [3900000, "1 h 5 min"],
  ])("formats durations", (n, expected) => {
    expect(formatDuration(n, "en")).toBe(expected);
    expect(formatDuration(n, "vi")).toBe(
      expected.replace("min", "phút").replace(/\bs$/, "giây").replace(/\bh\b/, "giờ"),
    );
  });
  it("handles invalid dates", () => {
    expect(formatDateTime("invalid", "en", "UTC")).toBe("No data");
    expect(formatRelativeTime("invalid", "vi")).toBe("Chưa có số liệu");
  });
});
