import { render, screen } from "@testing-library/react";
import { expect, it } from "vitest";
import { LocaleProvider } from "@/lib/i18n/provider";
import { StudioProvider } from "@/lib/studio-provider";
import { createHarness } from "@/lib/fixture/test-harness";
import { TestReport, reasonText } from "./test-report";

it.each([
  ["stale_head", "current commit", "commit hiện tại"],
  ["verify_failed", "failing checks", "thất bại"],
  ["no_tests", "test cases", "ca kiểm thử"],
  ["suite_missing", "missing required suites", "còn thiếu"],
  ["tests_dropped", "Restore", "Khôi phục"],
  ["criteria_missing", "evidence", "bằng chứng"],
  ["security_open", "security findings", "bảo mật"],
  ["review_changes", "review", "đánh giá"],
  ["review_invalid", "review", "đánh giá"],
])("explains %s in both languages", (code, en, vi) => {
  expect(reasonText(code, "en")).toContain(en);
  expect(reasonText(code, "vi")).toContain(vi);
});
it("includes unknown codes", () => expect(reasonText("future_code", "en")).toContain("future_code"));
it.each(["en", "vi"] as const)("shows zero cases, a drop and an unscanned report in %s", async (locale) => {
  localStorage.setItem("aegisflow.locale", locale);
  const h = createHarness();
  const request = (await h.client.snapshot(h.projectId)).requests[0];
  const report = await h.client.testReport(h.projectId, request.data.request_id);
  h.client.testReport = async () => ({
    ...report,
    scanned: false,
    suites: [{ id: "suite", executed: 0, passed: 0, failed: 0, skipped: 0, previousExecuted: 12 }],
  });
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <TestReport requestId={request.data.request_id} revision={request.revision} />
      </StudioProvider>
    </LocaleProvider>,
  );
  expect(await screen.findByText(locale === "vi" ? /Không có ca kiểm thử/ : /No test cases/)).toBeVisible();
  expect(screen.getByText(/12 → 0/)).toBeVisible();
  expect(screen.getByText(locale === "vi" ? "Chưa quét." : "Not scanned.")).toBeVisible();
  localStorage.clear();
});

it("reloads on revision and retains the report through loading and errors", async () => {
  localStorage.setItem("aegisflow.locale", "en");
  const h = createHarness();
  const request = (await h.client.snapshot(h.projectId)).requests.find((r) => r.data.key === "REQ-071")!;
  const first = await h.client.testReport(h.projectId, request.data.request_id);
  let reject!: (error: Error) => void;
  let calls = 0;
  h.client.testReport = () =>
    ++calls === 1
      ? Promise.resolve(first)
      : new Promise((_, fail) => {
          reject = fail;
        });
  const view = (revision: number) => (
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <TestReport requestId={request.data.request_id} revision={revision} />
      </StudioProvider>
    </LocaleProvider>
  );
  const { rerender } = render(view(1));
  expect(await screen.findByText("Everything required is proven.")).toBeVisible();
  rerender(view(2));
  expect(await screen.findByText("Loading report…")).toBeVisible();
  expect(screen.getByText("Everything required is proven.")).toBeVisible();
  reject(new Error("unavailable"));
  expect(await screen.findByRole("alert")).toHaveTextContent("Could not load the report.");
  expect(screen.getByText("Everything required is proven.")).toBeVisible();
  expect(calls).toBe(2);
  localStorage.clear();
});

it("collapses long reason items and distinguishes an empty scan", async () => {
  localStorage.setItem("aegisflow.locale", "en");
  const h = createHarness();
  const request = (await h.client.snapshot(h.projectId)).requests.find((r) => r.data.key === "REQ-073")!;
  const report = await h.client.testReport(h.projectId, request.data.request_id);
  h.client.testReport = async () => ({
    ...report,
    findings: [],
    reasons: [{ code: "suite_missing", items: Array.from({ length: 11 }, (_, i) => `suite-${i}`) }],
  });
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <TestReport requestId={request.data.request_id} revision={request.revision} />
      </StudioProvider>
    </LocaleProvider>,
  );
  expect(await screen.findByText("No findings.")).toBeVisible();
  expect(screen.getByText("suite-10")).not.toBeVisible();
  screen.getByText("Show more (1)").click();
  expect(screen.getByText("suite-10")).toBeVisible();
  localStorage.clear();
});

it("lists the worst finding first and says when checks are under way", async () => {
  localStorage.setItem("aegisflow.locale", "en");
  const h = createHarness();
  const request = (await h.client.snapshot(h.projectId)).requests.find((r) => r.data.key === "REQ-073")!;
  const report = await h.client.testReport(h.projectId, request.data.request_id);
  h.client.testReport = async () => ({
    ...report,
    state: "waiting",
    findings: ["low", "odd", "critical", "high"].map((severity) => ({ ...report.findings[0], severity })),
  });
  const { container } = render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <TestReport requestId={request.data.request_id} revision={request.revision} />
      </StudioProvider>
    </LocaleProvider>,
  );
  expect(await screen.findByText(/Checks are under way/)).toBeVisible();
  const text = container.textContent!;
  const order = ["critical ·", "high ·", "low ·", "odd ·"].map((value) => text.indexOf(value));
  expect(order).toEqual([...order].sort((a, b) => a - b));
  expect(order[0]).toBeGreaterThan(0);
  localStorage.clear();
});

it.each(["failed", "cancelled", "blocked"] as const)("explains stopped checks for %s", async (status) => {
  localStorage.setItem("aegisflow.locale", "en");
  const h = createHarness();
  const request = (await h.client.snapshot(h.projectId)).requests[0];
  const report = await h.client.testReport(h.projectId, request.data.request_id);
  h.client.testReport = async () => ({ ...report, state: "waiting", scanned: true });
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <TestReport requestId={request.data.request_id} revision={request.revision} status={status} />
      </StudioProvider>
    </LocaleProvider>,
  );
  expect(await screen.findByText(new RegExp(`Checks stopped before a conclusion.*${status}`))).toBeVisible();
  localStorage.clear();
});
