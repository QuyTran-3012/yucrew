import { render, screen } from "@testing-library/react";
import { expect, it } from "vitest";
import { ImpactReport } from "./impact-report";

it.each(["en", "vi"] as const)("shows stored impact and uncertainty in %s", (locale) => {
  render(
    <ImpactReport
      locale={locale}
      impacts={[
        {
          taskKey: "T1",
          relatedTests: null,
          currentReturned: false,
          previousReturned: false,
          previous: null,
          current: {
            state: "ok",
            mode: "without_map",
            counts: { fixed: 0, checked: 1, broken: 0, unknown: 0, not_checked: 0 },
            places: [
              { path: "src/example.ts", line: 12, name: "example", state: "checked", reason: "member_fits" },
            ],
            truncated: true,
            reasons: ["deadline"],
            tests: [],
            new_cycles: [],
          },
        },
      ]}
      truncated={false}
    />,
  );
  expect(screen.getByText(/src\/example.ts:12/)).toBeVisible();
  expect(screen.getByText(locale === "vi" ? /quá thời gian/i : /deadline/i)).toBeVisible();
  expect(screen.getByText(locale === "vi" ? /danh sách.*cắt/i : /list.*cut/i)).toBeVisible();
});

import { fireEvent, within } from "@testing-library/react";
import { impactSamples } from "@/lib/fixture/impact-samples";
import { impactReason, impactReasons } from "./impact-reasons";

const scenarios = [
  ["good", "Confirmed places checked", "Đã kiểm các nơi xác nhận"],
  ["missed", "Sent back to the agent", "Đã trả lại cho agent"],
  ["returned", "Sent back, then fixed", "Đã trả lại, sau đó đã sửa"],
  ["outside", "Outside approved files", "Ngoài file đã duyệt"],
  ["none", "The code map was unavailable.", "Bản đồ mã không sẵn sàng."],
  ["empty", "No confirmed uses found", "Không tìm thấy nơi dùng đã xác nhận"],
] as const;
it.each(
  scenarios.flatMap(
    ([name, en, vi]) =>
      [
        [name, "en", en],
        [name, "vi", vi],
      ] as const,
  ),
)("renders %s in %s", (name, locale, text) => {
  const current = impactSamples[name];
  render(
    <ImpactReport
      locale={locale}
      truncated={false}
      impacts={[
        {
          taskKey: "T1",
          currentReturned: name === "missed",
          previousReturned: name === "returned",
          current,
          previous: name === "returned" ? impactSamples.missed : null,
          relatedTests: { executed: 3, passed: 2, failed: 1, skipped: 0 },
        },
      ]}
      questionTaskKey="T1"
      question={<button>Manager question</button>}
    />,
  );
  expect(screen.getAllByText((value) => value.includes(text))[0]).toBeVisible();
  expect(screen.getByText(locale === "vi" ? /Kết quả nhóm: đã chạy 3/ : /Group result: 3 run/)).toBeVisible();
  if (name === "outside") {
    expect(screen.getByRole("button", { name: "Manager question" })).toBeVisible();
    expect(screen.getByText(/orders → discounts → orders/)).toBeVisible();
  } else expect(screen.queryByRole("button", { name: "Manager question" })).not.toBeInTheDocument();
  if (name === "empty")
    expect(screen.getByText(locale === "vi" ? /không chứng minh/ : /does not prove/)).toBeVisible();
  if (name === "good")
    expect(screen.getByText(locale === "vi" ? "Nơi có thể sử dụng" : "Possible uses")).toBeVisible();
});

it("explains every registered reason in both languages and keeps unknown codes", () => {
  for (const [code, [en, vi]] of Object.entries(impactReasons)) {
    expect(impactReason(code, "en")).toBe(en);
    expect(impactReason(code, "vi")).toBe(vi);
    expect(en).not.toBe(code);
    expect(vi).not.toBe(code);
  }
  expect(impactReason("future_reason", "en")).toBe("future_reason");
  expect(impactReason("future_reason", "vi")).toBe("future_reason");
});

it("keeps 100 long paths readable behind a keyboard-operable disclosure", () => {
  const places = Array.from({ length: 100 }, (_, i) => ({
    path: `src/${"long-path-".repeat(20)}${i}.ts`,
    line: i + 1,
    name: "calculate",
    state: "checked" as const,
    reason: "call_fits",
  }));
  render(
    <ImpactReport
      locale="en"
      truncated
      impacts={[
        {
          taskKey: "T1",
          currentReturned: false,
          previousReturned: false,
          previous: null,
          relatedTests: null,
          current: { ...impactSamples.good, places, truncated: true },
        },
      ]}
    />,
  );
  const disclosure = screen.getByText("Show more (90)");
  expect(disclosure.tagName).toBe("SUMMARY");
  expect(within(disclosure.parentElement!).getAllByRole("listitem", { hidden: true })).toHaveLength(90);
  fireEvent.click(disclosure);
  expect(screen.getByText(new RegExp(`99\\.ts:100`))).toBeVisible();
  expect(screen.getByText("The places list was cut short.")).toBeVisible();
  expect(screen.getByText("The task list was cut short.")).toBeVisible();
});

it("provides the six sample situations and the 100-place sample to the fixture client", async () => {
  const { fixtureImpact } = await import("@/lib/fixture/impact-samples");
  for (const key of ["REQ-073", "REQ-074", "REQ-075", "REQ-076", "REQ-077", "REQ-078", "REQ-079"]) {
    expect(fixtureImpact(key, "T1")).toHaveLength(1);
  }
  expect(fixtureImpact("REQ-073", "T1")[0].current.places).toHaveLength(100);
  expect(fixtureImpact("REQ-071", "T1")).toEqual([]);
});

it("does not infer a return or attach another task's question from impact states alone", () => {
  render(
    <ImpactReport
      locale="en"
      truncated={false}
      question={<button>Other task question</button>}
      questionTaskKey="other"
      impacts={[
        {
          taskKey: "T1",
          current: impactSamples.returned,
          previous: impactSamples.missed,
          currentReturned: false,
          previousReturned: false,
          relatedTests: null,
        },
      ]}
    />,
  );
  expect(screen.getAllByText("Previously broken, now checked")[0]).toBeVisible();
  expect(screen.queryByText("Sent back, then fixed")).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Other task question" })).not.toBeInTheDocument();
});

it("names each task by its own key, in the order of the plan", () => {
  const impact = {
    currentReturned: false,
    previousReturned: false,
    previous: null,
    relatedTests: null,
    current: impactSamples.good,
  };
  render(
    <ImpactReport
      locale="en"
      truncated={false}
      impacts={["TASK-10", "TASK-2"].map((taskKey) => ({ ...impact, taskKey }))}
    />,
  );
  expect(screen.getAllByRole("heading", { level: 3 }).map((h) => h.textContent)).toEqual([
    "TASK-2",
    "TASK-10",
  ]);
});

it.each([
  [["parser_unavailable"], "None found."],
  [["cycles_not_checked"], "Import cycles were not checked."],
  [["deadline"], "Import cycles were not checked."],
  [["internal_error"], "Import cycles were not checked."],
] as const)("says whether cycles were checked when the reasons are %s", (reasons, text) => {
  render(
    <ImpactReport
      locale="en"
      truncated={false}
      impacts={[
        {
          taskKey: "T1",
          currentReturned: false,
          previousReturned: false,
          previous: null,
          relatedTests: null,
          current: { ...impactSamples.good, state: "not_checked", reasons: [...reasons] },
        },
      ]}
    />,
  );
  expect(screen.getByText(text)).toBeVisible();
});
