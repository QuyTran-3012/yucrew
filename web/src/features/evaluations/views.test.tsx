import { fireEvent, screen, within } from "@testing-library/react";
import { beforeEach, describe, expect, it } from "vitest";
import { fixtureCases, fixtureRelease, fixtureSubjects } from "@/lib/fixture/evaluations";
import type { EvaluationCase, StudioClient } from "@/lib/studio-client";
import { codeSentences, sentence } from "./codes";
import { open } from "./test-support";

beforeEach(() => localStorage.clear());
const never = () => new Promise<never>(() => {});
const failing = () => Promise.reject(new Error("cases_unavailable"));
const sections = [
  ["", "releaseView"],
  ["?tab=cases", "evaluationCases"],
  ["?tab=versions", "evaluationVersion"],
  ["?tab=office", "officeComparison"],
] as const;

describe("each tab", () => {
  it.each(sections)("shows loading and error for %s", async (search, method) => {
    const loading = open(search, () => ({ [method]: never }) as Partial<StudioClient>);
    expect(await screen.findByRole("status")).toHaveTextContent("Loading…");
    loading.unmount();
    let calls = 0;
    open(search, () => ({ [method]: () => (calls++, failing()) }) as Partial<StudioClient>);
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("Could not load this section.");
    expect(alert).toHaveTextContent("The evaluation cases cannot be read.");
    fireEvent.click(within(alert).getByRole("button", { name: "Retry" }));
    await screen.findByRole("alert");
    expect(calls).toBe(2);
  });

  it("shows empty states", async () => {
    const release = open("", () => ({
      releaseView: async () => ({
        ...fixtureRelease,
        dependencies: [],
        evidence: [],
        capabilities: [],
        commit: null,
        imageDigest: null,
        clis: {},
        missing: ["current:commit", "current:image", "current:cli"],
      }),
    }));
    expect(await screen.findAllByText("Nothing is listed here.")).toHaveLength(3);
    expect(screen.getAllByText("Not measured")).toHaveLength(3);
    for (const code of ["current:commit", "current:image", "current:cli"])
      expect(screen.getByText(sentence("en", code))).toBeInTheDocument();
    release.unmount();
    const cases = open("?tab=cases", () => ({ evaluationCases: async () => [] }));
    expect(await screen.findByText("There are no evaluation cases.")).toBeInTheDocument();
    cases.unmount();
    open("?tab=versions", (client) => ({
      evaluationVersion: async () => ({
        ...(await client.evaluationVersion()),
        active: null,
        installed: null,
        known: [],
        history: [],
      }),
    }));
    expect(await screen.findByText("No version has been activated yet.")).toBeInTheDocument();
    expect(screen.getByText("The installed version could not be read.")).toBeInTheDocument();
    expect(screen.getByText(/nothing to compare yet/)).toBeInTheDocument();
  });

  it("says one sentence while AI Office is not imported", async () => {
    open("?tab=office");
    expect(await screen.findByText(/No AI Office export has been imported yet/)).toHaveTextContent(
      "aegisflow.evaluation.import_command --office",
    );
    expect(screen.queryByRole("table")).toBeNull();
  });

  it("compares both systems per workflow and never shows a missing measure as 0", async () => {
    open("?tab=office", (client) => ({
      officeComparison: async () => {
        const data = await client.officeComparison();
        const feature = {
          ...data.workflows[0],
          aegisflow: {
            ...data.workflows[0].aegisflow,
            successRate: { state: "measured" as const, value: 0.5 },
          },
          verdict: "worse" as const,
          reasons: ["lower_success_rate"],
        };
        return { ...data, state: "measured", recordedAt: "2026-12-22T09:00:00Z", workflows: [feature] };
      },
    }));
    const table = await screen.findByRole("table", { name: "Feature" });
    const headers = Array.from(table.querySelectorAll("thead th"))
      .slice(1)
      .map((h) => h.textContent);
    for (const item of table.querySelectorAll("tbody tr"))
      expect(
        Array.from(item.querySelectorAll("td[data-label]"), (cell) => cell.getAttribute("data-label")),
      ).toEqual(headers);
    const row = within(table).getByText("Success rate").closest("tr")!;
    expect([...row.querySelectorAll("td")].map((cell) => cell.textContent)).toEqual([
      "Success rate",
      "50%",
      "Not measured",
    ]);
    expect(screen.getByText("Lower success rate.")).toBeInTheDocument();
    expect(screen.getByText("YuCrew is worse")).toBeInTheDocument();
  });
});

describe("release", () => {
  it("states the conclusion first and keeps the three blocks apart", async () => {
    open();
    expect(await screen.findByRole("heading", { name: "This build may not be used" })).toBeInTheDocument();
    expect(screen.getByText("2 dependencies are not met.")).toBeInTheDocument();
    expect(screen.getAllByRole("region").map((item) => item.getAttribute("aria-label"))).toEqual([
      "This build may not be used",
      "Dependencies",
      "Evidence",
      "Capabilities",
    ]);
    const evidence = screen.getByRole("region", { name: "Evidence" });
    expect(evidence.querySelectorAll("details")).toHaveLength(13);
    const skipped = within(evidence).getByText("P0-2").closest("details")!;
    expect(skipped).toHaveTextContent("Not met");
    expect(skipped).toHaveTextContent("The test was skipped.");
    expect(skipped).toHaveTextContent("backend/tests/fixture/test_1.py::test_case");
    for (const badge of evidence.querySelectorAll("summary span.inline-flex"))
      expect(badge.querySelector("svg")).not.toBeNull();
    expect(document.body.textContent).not.toMatch(/\d%/);
  });
});

describe("cases", () => {
  const rowOf = async (name: string) => (await screen.findByRole("link", { name })).closest("tr")!;

  it("keeps the three kinds in separate columns and shows why a result is blocked", async () => {
    open("?tab=cases");
    const row = await rowOf("gate-pr-stale");
    const table = row.closest("table")!;
    const headers = Array.from(table.querySelectorAll("thead th"))
      .slice(1)
      .map((h) => h.textContent);
    for (const item of table.querySelectorAll("tbody tr"))
      expect(
        Array.from(item.querySelectorAll("td[data-label]"), (cell) => cell.getAttribute("data-label")),
      ).toEqual(headers);
    const cells = [...row.querySelectorAll("td")].map((cell) => cell.textContent);
    expect(cells[2]).toBe("PassedScore: 100");
    expect(cells[3]).toBe("BlockedScore: 98The evidence belongs to an older commit.");
    expect(cells[4]).toBe("Not measured");
    expect((await rowOf("implement-scope")).textContent).toContain("Score: 60–85");
    expect(screen.getAllByRole("columnheader").map((cell) => cell.textContent)).toEqual([
      "Case",
      "Workflow",
      "Contract",
      "Simulated",
      "Live",
    ]);
  });

  const leaking: EvaluationCase = {
    ...fixtureCases.at(-1)!,
    workflow: "secretflow",
    stage: "review",
    category: "secret-category",
    description: "secret-description",
    results: {
      contract: { ...fixtureCases[1].results.simulated!, tokens: { state: "measured", value: 4321 } },
      simulated: null,
      live: null,
    },
  };
  const holdout = () => ({
    evaluationCases: async () => [leaking],
    evaluationCase: async () => ({
      case: leaking,
      history: [
        {
          evidenceKind: "contract" as const,
          result: leaking.results.contract!,
          stages: [
            {
              stage: "review",
              verdict: "blocked" as const,
              blockingFacts: ["stale_head"],
              lower: 98,
              upper: 98,
            },
          ],
        },
      ],
      nextCursor: null,
    }),
  });

  it.each(["?tab=cases", "?tab=cases&case=sealed-01&version=1"])(
    "shows only id, version and result of a holdout case at %s",
    async (search) => {
      open(search, holdout);
      expect(await screen.findByText(/kept for independent evaluation/)).toBeInTheDocument();
      expect(screen.getAllByText("Blocked").length).toBeGreaterThan(0);
      expect(document.body.textContent).not.toMatch(/secret|Secretflow|98|4321|older commit|Review|Score/);
    },
  );

  it("shows a sealed case in the comparison as verdicts only, like the list does", async () => {
    const value = leaking.results.contract!;
    open("?tab=versions", (client) => ({
      evaluationComparison: async (left, right) => ({
        ...(await client.evaluationComparison(left, right)),
        contract: [
          {
            id: "sealed-01",
            version: "1",
            split: "holdout",
            left: value,
            right: value,
            tokenDifference: { state: "measured", value: -4321 },
            exclusionReasons: ["left:blocked"],
            better: true,
          },
        ],
        simulated: [],
      }),
    }));
    fireEvent.click(await screen.findByRole("button", { name: "Compare" }));
    const contract = await screen.findByRole("region", { name: "Contract" });
    expect(contract).toHaveTextContent("sealed-01");
    expect(within(contract).getAllByText("Blocked")).toHaveLength(2);
    expect(contract).toHaveTextContent(/kept for independent evaluation/);
    expect(contract.textContent).not.toMatch(/98|4,321|older commit|Score|Token difference|better/i);
  });

  it("filters by workflow, kind and result and keeps the filter in the address", async () => {
    const view = open("?tab=cases");
    await rowOf("intake-accept");
    fireEvent.change(screen.getByLabelText("Result"), { target: { value: "blocked" } });
    expect(screen.getByRole("link", { name: "gate-pr-stale" })).toBeInTheDocument();
    expect(screen.queryByRole("link", { name: "intake-accept" })).toBeNull();
    fireEvent.change(screen.getByLabelText("Evidence kind"), { target: { value: "contract" } });
    expect(screen.getByText("No case matches these filters.")).toBeInTheDocument();
    expect(window.location.search).toBe("?tab=cases&kind=contract&result=blocked");
    view.unmount();
    open("?tab=cases&workflow=bugfix");
    await rowOf("implement-scope");
    expect(screen.getAllByRole("row")).toHaveLength(2);
  });

  it("opens a case with its history and stages", async () => {
    open("?tab=cases");
    fireEvent.click(await screen.findByRole("link", { name: "gate-pr-stale" }));
    expect((await screen.findAllByRole("list", { name: "Stages" }))[0]).toHaveTextContent("Review");
    expect(window.location.search).toBe("?tab=cases&case=gate-pr-stale&version=1");
    expect(screen.getAllByText(/1,200/)).toHaveLength(2);
    fireEvent.click(screen.getByRole("button", { name: "Back to cases" }));
    expect(await screen.findByRole("link", { name: "intake-accept" })).toBeInTheDocument();
  });
});

describe("versions", () => {
  it("labels both comparison values with their column headings", async () => {
    open("?tab=versions", (client) => ({
      evaluationVersion: async () => ({
        ...(await client.evaluationVersion()),
        active: fixtureSubjects.previous,
      }),
    }));
    await screen.findByRole("table", { name: /Differences/ });
    fireEvent.click(screen.getByRole("button", { name: "Compare" }));
    const region = await screen.findByRole("region", { name: "Simulated" });
    const table = region.querySelector("table")!;
    const headers = Array.from(table.querySelectorAll("thead th"), (h) => h.textContent);
    const rows = table.querySelectorAll("tbody tr");
    expect(rows.length).toBeGreaterThan(0);
    for (const row of rows)
      expect(
        Array.from(row.querySelectorAll("td[data-label]"), (cell) => cell.getAttribute("data-label")),
      ).toEqual(headers);
  });

  it("shows the differences by part and compares two known versions", async () => {
    open("?tab=versions", (client) => ({
      evaluationVersion: async () => ({
        ...(await client.evaluationVersion()),
        active: fixtureSubjects.previous,
      }),
    }));
    const table = await screen.findByRole("table", { name: /Differences/ });
    const headers = Array.from(table.querySelectorAll("thead th"))
      .slice(1)
      .map((h) => h.textContent);
    for (const row of table.querySelectorAll("tbody tr"))
      expect(
        Array.from(row.querySelectorAll("td[data-label]"), (cell) => cell.getAttribute("data-label")),
      ).toEqual(headers);
    expect(within(table).getByText("Prompts").closest("td")).toHaveTextContent("PromptsDiffers");
    expect(within(table).getByText("Skills").closest("td")).toHaveTextContent("SkillsSame");
    expect(within(table).getByText("Models").closest("tr")).toHaveTextContent("claude-fixture-2");
    fireEvent.click(screen.getByRole("button", { name: "Compare" }));
    const simulated = await screen.findByRole("region", { name: "Simulated" });
    expect(simulated).toHaveTextContent("Not measured");
    expect(simulated).toHaveTextContent("The first version has no result.");
    expect(screen.getByRole("region", { name: "Live" })).toHaveTextContent("No case was run");
    expect(screen.getByRole("region", { name: "Contract" })).toHaveTextContent("-150");
  });
});

it("is Vietnamese when the console is", async () => {
  open("", undefined, "vi");
  expect(await screen.findByRole("heading", { name: "Chưa được dùng bản này" })).toBeInTheDocument();
  expect(screen.getByRole("heading", { level: 1, name: "Đánh giá" })).toBeInTheDocument();
  expect(screen.getByText("Test bị bỏ qua.")).toBeInTheDocument();
  fireEvent.mouseDown(screen.getByRole("tab", { name: "Ca kiểm" }));
  fireEvent.click(screen.getByRole("tab", { name: "Ca kiểm" }));
  expect(await screen.findByText("Bằng chứng thuộc commit cũ.")).toBeInTheDocument();
});

it("has a sentence in both languages for every code and a general one for others", () => {
  for (const [code, [en, vi]] of Object.entries(codeSentences)) {
    expect(en, code).toBeTruthy();
    expect(vi, code).toBeTruthy();
  }
  expect(sentence("en", "evidence:P1-3")).toBe("Evidence code P1-3 is not met.");
  expect(sentence("vi", "evaluation:gate/2:live")).toBe("Ca kiểm gate/2 (live) bị chặn.");
  expect(sentence("en", "brand_new_code")).toContain("another reason (brand_new_code)");
  expect(sentence("vi", "toString")).toContain("lý do khác (toString)");
});
