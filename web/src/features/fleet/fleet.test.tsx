import { describe, expect, it } from "vitest";
import { formatRate, formatCost } from "./fleet";

describe("fleet formatting", () => {
  it("distinguishes missing and small samples", () => {
    expect(formatRate({ valid: 0, passed: 0, rate: null }, { valid: 0, passed: 0, rate: null }, "en")).toBe(
      "No data",
    );
    expect(formatRate({ valid: 4, passed: 3, rate: null }, { valid: 0, passed: 0, rate: null }, "en")).toBe(
      "3 of 4 passed",
    );
    expect(formatRate({ valid: 4, passed: 3, rate: null }, { valid: 0, passed: 0, rate: null }, "vi")).toBe(
      "3 trên 4 đạt",
    );
    expect(formatRate({ valid: 5, passed: 4, rate: 0.8 }, { valid: 5, passed: 3, rate: 0.6 }, "en")).toBe(
      "80% ↑ was 60%",
    );
    expect(formatRate({ valid: 5, passed: 3, rate: 0.6 }, { valid: 5, passed: 4, rate: 0.8 }, "en")).toBe(
      "60% ↓ was 80%",
    );
  });
  it("distinguishes missing, empty and multiple currencies", () => {
    expect(formatCost(null, "en")).toBe("No data");
    expect(formatCost({}, "en")).toBe("$0.00");
    expect(formatCost({ USD: "1.25", EUR: "2.50" }, "en")).toBe("$1.25, 2.50 EUR");
    expect(formatCost({ USD: "0.005" }, "en")).toBe("<$0.01");
  });
});

import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { vi } from "vitest";
import { FleetPage, FleetTable } from "./fleet";
import { LocaleProvider } from "@/lib/i18n/provider";
import type { Fleet } from "@/lib/agent-management";
const mock = vi.hoisted(() => ({
  client: { fleet: vi.fn(), agentRegistry: vi.fn() },
  projects: [
    { projectId: "a", name: "Alpha" },
    { projectId: "b", name: "Beta" },
  ],
}));
vi.mock("@/lib/studio-provider", () => ({ useStudio: () => mock }));
const row: Fleet["rows"][number] = {
  role: "developer",
  state: "running",
  sources: ["simulated"],
  current: { valid: 4, passed: 3, rate: null },
  previous: { valid: 0, passed: 0, rate: null },
  change: null,
  tokens24h: null,
  cost24h: null,
  missingUsage24h: 1,
  decisions7d: null,
};
const answer = (rows = [row]): Fleet => ({ rows, asOf: "2026-12-26T00:00:00Z", unknownStages: 0 });
function mount(element: React.ReactNode) {
  return render(<LocaleProvider>{element}</LocaleProvider>);
}
it("shows running, simulated and missing usage even when registry fails", async () => {
  mock.client.fleet.mockResolvedValue(answer());
  mock.client.agentRegistry.mockRejectedValue(new Error());
  mount(<FleetPage />);
  expect(await screen.findByText("3 of 4 passed")).toBeInTheDocument();
  expect(screen.getByText("Running")).toBeInTheDocument();
  expect(screen.getByText(/Only simulated runs/)).toBeInTheDocument();
  expect(screen.getByText(/Some token numbers/)).toBeInTheDocument();
  expect(screen.getByText("–")).toBeInTheDocument();
  expect(screen.getByRole("link", { name: "Settings" })).toHaveAttribute(
    "href",
    expect.stringContaining("/workspace/agents?stage="),
  );
});
it("retries after an error", async () => {
  mock.client.fleet.mockReset().mockRejectedValueOnce(new Error()).mockResolvedValue(answer());
  mock.client.agentRegistry.mockRejectedValue(new Error());
  mount(<FleetPage />);
  fireEvent.click(await screen.findByRole("button", { name: "Try again" }));
  expect(await screen.findByText("3 of 4 passed")).toBeInTheDocument();
});
it("filters by project and ignores late results", async () => {
  let resolveOld!: (value: Fleet) => void;
  mock.client.fleet.mockReset().mockImplementation((id?: string) =>
    id === "a"
      ? new Promise<Fleet>((resolve) => {
          resolveOld = resolve;
        })
      : Promise.resolve(answer([{ ...row, role: id === "b" ? "reviewer" : "planner" }])),
  );
  mock.client.agentRegistry.mockRejectedValue(new Error());
  window.history.replaceState(null, "", "/fleet");
  mount(<FleetPage />);
  await screen.findByText("Planner");
  fireEvent.change(screen.getByLabelText("Project"), { target: { value: "a" } });
  await waitFor(() => expect(mock.client.fleet).toHaveBeenCalledWith("a"));
  fireEvent.change(screen.getByLabelText("Project"), { target: { value: "b" } });
  expect(await screen.findByText("Reviewer")).toBeInTheDocument();
  resolveOld(answer([{ ...row, role: "developer" }]));
  await waitFor(() => expect(screen.queryByText("Developer")).not.toBeInTheDocument());
  expect(window.location.search).toBe("?project=b");
});
it("shows identical row values in overview and fleet", async () => {
  mock.client.fleet.mockReset().mockResolvedValue(answer());
  mock.client.agentRegistry.mockRejectedValue(new Error());
  const view = mount(<FleetTable compact projectId="a" />);
  const compact = await screen.findByRole("region", { name: "Agent fleet" });
  expect(within(compact).getByText("3 of 4 passed")).toBeInTheDocument();
  const headers = within(compact)
    .getAllByRole("columnheader")
    .slice(1)
    .map((h) => h.textContent);
  const rows = within(compact).getAllByRole("row").slice(1);
  for (const row of rows)
    expect(
      Array.from(row.querySelectorAll("td[data-label]"), (cell) => cell.getAttribute("data-label")),
    ).toEqual(headers);
  view.unmount();
  mount(<FleetTable projectId="a" />);
  expect(await screen.findByText("3 of 4 passed")).toBeInTheDocument();
  expect(mock.client.fleet).toHaveBeenCalledWith("a");
});

const askMock = vi.hoisted(() => ({ openAsk: vi.fn(), enabled: false }));
vi.mock("@/features/ask-manager/ask-provider", () => ({
  useOptionalAsk: () => (askMock.enabled ? { openAsk: askMock.openAsk } : null),
}));

it("keeps the filter and disables explanations for roles without runs", async () => {
  askMock.enabled = true;
  window.history.replaceState(null, "", "/fleet?project=a");
  mock.client.fleet.mockResolvedValue(
    answer([row, { ...row, role: "tester", current: { valid: 0, passed: 0, rate: null } }]),
  );
  mock.client.agentRegistry.mockRejectedValue(new Error());
  mount(<FleetPage />);
  fireEvent.click(await screen.findByRole("button", { name: "Why did this change?: Developer" }));
  expect(askMock.openAsk).toHaveBeenLastCalledWith({
    projectId: "a",
    ask: { kind: "explain", screen: "fleet", text: "Why did this change? Developer" },
  });
  expect(screen.getByRole("button", { name: "Why did this change?: Tester" })).toBeDisabled();
  expect(screen.getByLabelText("Project")).toHaveValue("a");
  askMock.enabled = false;
});
