import { render, screen, fireEvent } from "@testing-library/react";
import { expect, it } from "vitest";
import { LocaleProvider } from "@/lib/i18n/provider";
import { ArtifactContent } from "./artifact-content";
import { libraryText } from "./messages";
it("shows browser comparison with an image, ratio and reported threshold state", () => {
  render(
    <LocaleProvider>
      <ArtifactContent
        client={{ screenshotUrl: () => "/fixture/design/ready-1440.svg" } as never}
        content={{
          kind: "browser_qa",
          value: {
            baseline_digest: "baseline",
            passed: true,
            criteria: [],
            routes: [
              {
                url: "/notes",
                axe: [],
                console_errors: [],
                request_errors: [],
                screenshot: {
                  comparison_key: "%2Fnotes|ready|1440x900|en|light|v1",
                  path: "fixture/design/ready-1440.svg",
                  sha256: "abc123456",
                },
              },
            ],
            visual_diff: [
              {
                comparison_key: "%2Fnotes|ready|1440x900|en|light|v1",
                actual_sha256: "abc123456",
                expected_sha256: "def123456",
                passed: true,
                ratio: 0.125,
              },
            ],
          },
        }}
      />
    </LocaleProvider>,
  );
  fireEvent.click(screen.getByText(/Passed/));
  expect(screen.getByText(/12.5%/)).toBeInTheDocument();
  expect(screen.getByText("Threshold not reported")).toBeInTheDocument();
  expect(screen.getAllByRole("img", { name: /\/notes/ })[0]).toBeInTheDocument();
});
it("renders security findings with translated severity and status", () => {
  render(
    <LocaleProvider>
      <ArtifactContent
        content={{
          kind: "security",
          value: {
            passed: false,
            llm_notes: "",
            findings: [
              {
                file: "src/a.ts",
                line: 4,
                rule: "scope",
                tool: "scan",
                severity: "critical",
                status: "open",
              },
            ],
          },
        }}
      />
    </LocaleProvider>,
  );
  expect(screen.getByText(/Critical · src\/a.ts:4 · scope · Open/)).toBeInTheDocument();
});
it("renders nested token values as readable text", () => {
  render(
    <LocaleProvider>
      <ArtifactContent
        content={{
          kind: "tokens",
          value: { digest: "abcdef12", used: { spacing: { compact: "4px" } }, proposed: [] },
        }}
      />
    </LocaleProvider>,
  );
  expect(screen.getByText(/compact/)).toHaveTextContent("4px");
  expect(screen.queryByText(/\[object Object\]/)).not.toBeInTheDocument();
});
it("shows image failure, failed comparisons first, counts and unknown notes", () => {
  const key = (state: string) => `%2Fnotes|${state}|1440x900|en|light|v1`;
  const shot = (state: string) => ({ comparison_key: key(state), path: "unused", sha256: "a".repeat(64) });
  render(
    <LocaleProvider>
      <ArtifactContent
        client={{ screenshotUrl: () => "/broken" } as never}
        content={{
          kind: "browser_qa",
          value: {
            baseline_digest: "baseline",
            passed: false,
            routes: ["ready", "error"].map((state) => ({
              url: "/notes",
              screenshot: shot(state),
              axe: [],
              console_errors: [],
              request_errors: [],
            })),
            visual_diff: ["ready", "error"].map((state) => ({
              comparison_key: key(state),
              expected_sha256: "b".repeat(64),
              actual_sha256: "a".repeat(64),
              ratio: 0.1,
              passed: state === "ready",
              different: 4,
              allowed: 3,
            })),
            criteria: [{ id: `visit:${key("error")}`, result: "fail", note: "unknown_code" }],
          },
        }}
      />
    </LocaleProvider>,
  );
  const summaries = screen.getAllByText(/notes ·/).filter((el) => el.tagName === "SUMMARY");
  expect(summaries[0]).toHaveTextContent("error");
  expect(summaries[0].parentElement).toHaveAttribute("open");
  expect(summaries[1].parentElement).not.toHaveAttribute("open");
  expect(screen.getAllByText(/4 \/ 3 pixels allowed/)[0]).toBeVisible();
  expect(screen.getByText(/unknown_code/)).toBeVisible();
  fireEvent.error(screen.getAllByRole("img")[0]);
  expect(screen.getByText(/Image not available/)).toBeVisible();
});
it("shows a missing baseline without visual comparisons", () => {
  render(
    <LocaleProvider>
      <ArtifactContent
        content={{
          kind: "browser_qa",
          value: {
            baseline_digest: "baseline",
            passed: false,
            visual_diff: [],
            criteria: [],
            routes: [
              {
                url: "/",
                screenshot: {
                  comparison_key: "%2F|ready|1440x900|en|light|v1",
                  path: "unused",
                  sha256: "a".repeat(64),
                },
                axe: [],
                console_errors: [],
                request_errors: [],
              },
            ],
          },
        }}
      />
    </LocaleProvider>,
  );
  expect(screen.getByText("No approved image")).toBeVisible();
});
it("opens a comparison with a passing image when its route has errors", () => {
  const key = "%2F|ready|1440x900|en|light|v1";
  render(
    <LocaleProvider>
      <ArtifactContent
        content={{
          kind: "browser_qa",
          value: {
            baseline_digest: "baseline",
            passed: false,
            criteria: [],
            routes: [
              {
                url: "/",
                screenshot: { comparison_key: key, path: "unused", sha256: "a".repeat(64) },
                axe: [],
                console_errors: ["console failure"],
                request_errors: [],
              },
            ],
            visual_diff: [
              {
                comparison_key: key,
                actual_sha256: "a".repeat(64),
                expected_sha256: "b".repeat(64),
                passed: true,
                ratio: 0,
              },
            ],
          },
        }}
      />
    </LocaleProvider>,
  );
  const summary = screen.getByText(/ready.*Failed/);
  expect(summary.parentElement).toHaveAttribute("open");
  expect(screen.getByText("console failure")).toBeVisible();
});

it.each(["en", "vi"] as const)("renders every library check state and all findings in %s", (locale) => {
  localStorage.setItem("aegisflow.locale", locale);
  const states = [
    "passed",
    "failed",
    "sample_only",
    "tool_missing",
    "tool_changed",
    "timeout",
    "oom",
    "report_invalid",
  ] as const;
  render(
    <LocaleProvider>
      <ArtifactContent
        content={{
          kind: "verify",
          value: {
            passed: false,
            scope: "task",
            snapshot_id: "snapshot",
            suites: [],
            commands: [],
            library: states.map((state, i) => ({
              id: `check-${i}`,
              mode: "advisory",
              state,
              findings:
                i === 0
                  ? Array.from({ length: 200 }, (_, n) => ({
                      rule: `rule-${n}`,
                      path: "src/a.ts",
                      line: n + 1,
                      new: n % 2 === 0,
                    }))
                  : [],
              omitted: i === 0 ? 3 : 0,
            })),
            library_omitted: [{ id: "omitted-check", reason: "budget" }],
          },
        }}
      />
    </LocaleProvider>,
  );
  for (let i = 0; i < 8; i++) expect(screen.getByText(`check-${i}`)).toBeVisible();
  for (const sentence of Object.values(libraryText[locale].states))
    expect(screen.getByText(sentence)).toBeVisible();
  expect(screen.getByText(/rule-199/)).toBeInTheDocument();
  expect(screen.getAllByText(new RegExp(libraryText[locale].findingsOmitted))).toHaveLength(1);
  expect(screen.getByText(/omitted-check/)).toBeVisible();
  expect(screen.getByText(locale === "vi" ? "Kiểm tra đã đạt." : "The check passed.")).toBeVisible();
  localStorage.clear();
});

it("keeps the same library message keys in both languages", async () => {
  const { libraryText } = await import("./messages");
  const keys = (value: object): string[] =>
    Object.entries(value)
      .flatMap(([key, child]) =>
        typeof child === "object" ? keys(child).map((part) => `${key}.${part}`) : [key],
      )
      .sort();
  expect(keys(libraryText.en)).toEqual(keys(libraryText.vi));
});

it("keeps a legacy verify artifact without a library section", () => {
  localStorage.setItem("aegisflow.locale", "en");
  render(
    <LocaleProvider>
      <ArtifactContent
        content={{
          kind: "verify",
          value: { passed: true, scope: "task", snapshot_id: "snapshot", suites: [], commands: [] },
        }}
      />
    </LocaleProvider>,
  );
  expect(screen.getByText("Passed")).toBeVisible();
  expect(screen.queryByText("Library checks")).not.toBeInTheDocument();
  localStorage.clear();
});

it("never displays screenshot archive text", () => {
  render(
    <LocaleProvider>
      <ArtifactContent content={{ kind: "text", value: "archive bytes" }} artifactKind="screenshots" />
    </LocaleProvider>,
  );
  expect(screen.queryByText("archive bytes")).not.toBeInTheDocument();
  expect(screen.getByText(/Browser QA result/)).toBeVisible();
});
