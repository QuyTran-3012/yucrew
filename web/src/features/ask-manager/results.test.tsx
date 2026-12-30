import { it, expect, vi } from "vitest";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { Results, safeRoute } from "./results";
import type { AskQuestion } from "@/lib/ask-manager";
const mock = vi.hoisted(() => ({ locale: "en" as "en" | "vi", client: { useAskDraft: vi.fn() } }));
vi.mock("@/lib/studio-provider", () => ({ useStudio: () => mock }));
vi.mock("@/lib/i18n/provider", () => ({ useLocale: () => ({ locale: mock.locale }) }));
const question = (overrides: Partial<AskQuestion> = {}): AskQuestion => ({
  id: "q",
  position: 1,
  kind: "report",
  language: "en",
  state: "done",
  reason: null,
  createdAt: "2026-12-26T12:00:00Z",
  endedAt: null,
  model: "m",
  tokens: 42,
  reusedAt: null,
  hidden: false,
  text: "question",
  answer: { blocks: [], results: [], sources: [], noSource: true, asOf: null },
  ...overrides,
});
const source = (n: number) => ({
  kind: "source",
  title: `Source ${n}`,
  requestKey: null,
  runNumber: null,
  route: "/manager",
});
it("renders citations, sources and safe local links", () => {
  const q = question();
  q.answer!.blocks = [
    { kind: "finding", text: "<img src=x onerror=alert(1)>", sources: [0, 4] },
    { kind: "maybe", text: "Perhaps", sources: [] },
    { kind: "open", route: "/manager" },
  ];
  q.answer!.sources = Array.from({ length: 5 }, (_, i) => source(i + 1));
  render(<Results question={q} screen="manager" />);
  expect(screen.getByText(/<img/)).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Source 1 [1]" })).toBeInTheDocument();
  expect(screen.getByRole("link", { name: "Open Manager" })).toHaveAttribute("href", "/manager");
  fireEvent.click(screen.getByRole("button", { name: "Source 5 [5]" }));
  expect(document.getElementById("source-q-4")).toHaveFocus();
  expect(screen.getByText("Source 5")).toBeInTheDocument();
  for (const route of ["//x", "/\\x", "https://x", "javascript:x"]) expect(safeRoute(route)).toBe(false);
});
it("hides missing streaming citations", () => {
  const q = question({ state: "running" });
  q.answer!.blocks = [{ kind: "finding", text: "Finding", sources: [1] }];
  render(<Results question={q} screen="manager" />);
  expect(screen.queryByText("[2]")).toBeNull();
  expect(screen.queryByText("No source")).toBeNull();
});
it("expands and collapses long text at a word", () => {
  const q = question();
  q.answer!.blocks = [{ kind: "finding", text: "word ".repeat(400) + "END", sources: [] }];
  render(<Results question={q} screen="manager" />);
  expect(screen.queryByText(/END/)).toBeNull();
  const b = screen.getByRole("button", { name: "Show the full answer" });
  expect(b).toHaveAttribute("aria-expanded", "false");
  fireEvent.click(b);
  expect(screen.getByText(/END/)).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "Show less" }));
  expect(screen.queryByText(/END/)).toBeNull();
});
it("withholds unsafe drafts", () => {
  const q = question();
  q.answer!.blocks = [{ kind: "draft", text: "", reason: "secret" }];
  render(<Results question={q} screen="registry:plan" />);
  expect(screen.getByText(/held back/)).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Use as draft" })).toBeNull();
});
it.each(["en", "vi"] as const)("keeps draft key after uncertain result in %s", async (locale) => {
  mock.locale = locale;
  mock.client.useAskDraft
    .mockReset()
    .mockResolvedValueOnce({ kind: "result_unknown" })
    .mockResolvedValueOnce({ kind: "recorded", value: { id: "d", revision: 1 } });
  const q = question();
  q.answer!.blocks = [{ kind: "draft", text: "draft", reason: null }];
  render(<Results question={q} screen="registry:plan" />);
  const label = locale === "en" ? "Use as draft" : "Dùng làm bản nháp";
  fireEvent.click(screen.getByRole("button", { name: label }));
  await waitFor(() => expect(mock.client.useAskDraft).toHaveBeenCalledTimes(1));
  fireEvent.click(await screen.findByRole("button", { name: label }));
  await waitFor(() => expect(mock.client.useAskDraft).toHaveBeenCalledTimes(2));
  expect(mock.client.useAskDraft.mock.calls[0][0].key).toBe(mock.client.useAskDraft.mock.calls[1][0].key);
  expect(await screen.findByRole("link", { name: /Agent Registry/ })).toHaveAttribute(
    "href",
    "/workspace/agents?stage=plan",
  );
  expect(screen.queryByRole("button", { name: label })).toBeNull();
  mock.locale = "en";
});
it("renders structured table data and the uncertain finding", () => {
  const q = question();
  q.answer!.results = [
    {
      name: "Cost",
      columns: ["role", "project_id", "tokens", "updated"],
      labels: ["Role", null, "Tokens", "Updated"],
      rows: [
        ["Agent", "internal-id", 12500, "2026-12-26T12:00:00+00:00"],
        ["Other", "internal-id", null, null],
      ],
      text: null,
      more: true,
      asOf: "2026-12-26T12:00:00Z",
    },
  ];
  q.answer!.blocks = [
    { kind: "table", result: 0, title: "Cost" },
    { kind: "maybe", text: "Possible cause", sources: [] },
  ];
  render(<Results question={q} screen="manager" />);
  expect(screen.getByRole("table", { name: "Cost" })).toHaveTextContent("No data");
  expect(screen.getByRole("table", { name: "Cost" })).toHaveTextContent("12,500");
  expect(document.body).not.toHaveTextContent(/internal-id|T12:00/);
  expect(screen.getByText("Only the first rows are shown.")).toBeInTheDocument();
  expect(screen.getByText(/Likely reason, not confirmed/).parentElement).toHaveClass("border-l-3");
});
it.each(["refused", "conflict", "not_found"])("explains draft result %s", async (kind) => {
  mock.client.useAskDraft.mockReset().mockResolvedValue({ kind });
  const q = question();
  q.answer!.blocks = [{ kind: "draft", text: "draft", reason: null }];
  render(<Results question={q} screen="registry:plan" />);
  fireEvent.click(screen.getByRole("button", { name: "Use as draft" }));
  expect(await screen.findByRole("alert")).toHaveTextContent(
    kind === "conflict" ? /already has a draft/ : kind === "not_found" ? /no longer available/ : /refused/,
  );
});
it("disables the draft button until the request completes", async () => {
  let resolve!: (value: { kind: string }) => void;
  mock.client.useAskDraft.mockReset().mockReturnValue(
    new Promise((r) => {
      resolve = r;
    }),
  );
  const q = question();
  q.answer!.blocks = [{ kind: "draft", text: "draft", reason: null }];
  render(<Results question={q} screen="registry:plan" />);
  const button = screen.getByRole("button", { name: "Use as draft" });
  fireEvent.click(button);
  expect(button).toBeDisabled();
  resolve({ kind: "not_found" });
  await screen.findByRole("alert");
});
it("never renders unsafe open routes as links", () => {
  const q = question();
  q.answer!.blocks = ["//x", "/\\x", "https://x", "javascript:x"].map((route) => ({
    kind: "open" as const,
    route,
  }));
  render(<Results question={q} screen="manager" />);
  expect(screen.queryAllByRole("link")).toHaveLength(0);
});
it("withholds unstable drafts too", () => {
  const q = question();
  q.answer!.blocks = [{ kind: "draft", text: "", reason: "unstable" }];
  render(<Results question={q} screen="registry:plan" />);
  expect(screen.getByText(/held back/)).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Use as draft" })).toBeNull();
});
it.each(["refused", "conflict", "not_found"])("explains draft result %s in Vietnamese", async (kind) => {
  mock.locale = "vi";
  mock.client.useAskDraft.mockReset().mockResolvedValue({ kind });
  const q = question();
  q.answer!.blocks = [{ kind: "draft", text: "draft", reason: null }];
  render(<Results question={q} screen="registry:plan" />);
  fireEvent.click(screen.getByRole("button", { name: "Dùng làm bản nháp" }));
  expect(await screen.findByRole("alert")).toHaveTextContent(
    kind === "conflict" ? /đang có bản nháp/ : kind === "not_found" ? /không còn khả dụng/ : /bị từ chối/,
  );
  mock.locale = "en";
});
it("shows cells that hold JSON as words", () => {
  const q = question();
  q.answer!.blocks = [{ kind: "table", result: 0, title: null }];
  q.answer!.results = [
    {
      name: "cost_summary",
      columns: ["cost", "details", "skills", "note"],
      labels: ["Cost", "Details", "Skills", "Note"],
      rows: [
        ["{}", '{"running":2,"projects":["Notes","Shop"]}', "[]", "{not json"],
        ['{"USD":"0.12"}', "{}", '["a","b"]', "too_few"],
      ],
      sources: [],
      more: false,
      asOf: null,
    },
  ] as never;
  render(<Results question={q} screen="manager" />);
  fireEvent.click(screen.getByRole("button", { name: "View details" }));
  const cells = screen.getAllByRole("cell").map((c) => c.textContent);
  expect(cells).toEqual([
    "No data",
    "running: 2 · projects: Notes, Shop",
    "No data",
    "{not json",
    "USD: 0.12",
    "No data",
    "a, b",
    "Too few runs",
  ]);
});
it("keeps a wide table out of the chat and shows it in a dialog", () => {
  const q = question();
  q.answer!.results = [
    {
      name: "Cost",
      columns: ["a", "b", "c", "d"],
      labels: ["Group", "Calls", "Tokens", "Output"],
      rows: [
        ["Mini web", 12, 7659245, 536360],
        ["All", 12, 7659245, 536360],
      ],
      text: null,
      more: false,
      asOf: "2026-12-29T06:43:00Z",
    },
  ];
  q.answer!.blocks = [{ kind: "table", result: 0, title: "Cost this week" }];
  render(<Results question={q} screen="overview" />);
  expect(screen.queryByRole("table")).toBeNull();
  expect(screen.getByText("7,659,245")).toBeInTheDocument();
  expect(screen.getByText("+ 1 more")).toBeInTheDocument();
  expect(screen.queryByText("+ 2 more")).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "View details" }));
  const table = within(screen.getByRole("dialog", { name: "Cost this week" })).getByRole("table");
  expect(within(table).getAllByRole("row")).toHaveLength(3);
  expect(table).toHaveTextContent("536,360");
});
