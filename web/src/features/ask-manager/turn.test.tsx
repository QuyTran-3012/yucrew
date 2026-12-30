import { describe, it, expect, vi } from "vitest";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import type { AskQuestion } from "@/lib/ask-manager";
import { Turn } from "./turn";
const mock = vi.hoisted(() => ({
  locale: "en" as "en" | "vi",
  client: { askMarkdown: vi.fn(), useAskDraft: vi.fn() },
}));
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
  text: "<img src=x onerror=alert(1)>",
  answer: { blocks: [], results: [], sources: [], noSource: true, asOf: "2026-12-26T12:00:00Z" },
  ...overrides,
});
const mount = (q: AskQuestion) =>
  render(<Turn question={q} screen="registry:plan" stop={vi.fn()} again={vi.fn()} />);
describe("turn", () => {
  it("renders the question as text and the working badge and stop", () => {
    mount(question({ state: "running" }));
    expect(screen.getByText(/<img/)).toBeInTheDocument();
    expect(document.querySelector("img")).toBeNull();
    expect(screen.getByText("You:")).toHaveClass("sr-only");
    expect(screen.getByRole("status")).toHaveTextContent("Reading YuCrew data");
    expect(screen.getByRole("button", { name: "Stop" })).toBeInTheDocument();
  });
  it("shows nothing of a hidden question", () => {
    mount(question({ hidden: true, text: null, answer: null }));
    expect(screen.getByRole("article")).toHaveTextContent(/^This answer is no longer available\.$/);
  });
  it("formats answer and saved times", () => {
    mount(question({ reusedAt: "2026-12-26T12:00:00Z" }));
    expect(screen.queryByText(/2026-12-26T12:00:00Z/)).toBeNull();
  });
  it.each(["en", "vi"] as const)("shows no AI for quick answers in %s", (locale) => {
    mock.locale = locale;
    mount(question({ kind: "quick", tokens: 42 }));
    expect(screen.getByText(locale === "en" ? /no AI used/ : /không dùng AI/)).toBeInTheDocument();
    mock.locale = "en";
  });
  it.each(["en", "vi"] as const)("shows failed question recovery in %s", (locale) => {
    mock.locale = locale;
    mount(question({ kind: "chat", state: "failed", reason: "no_account" }));
    expect(
      screen.getByRole("link", { name: locale === "vi" ? "Tài khoản và model" : "Accounts & models" }),
    ).toHaveAttribute("href", "/workspace/runtime");
    expect(
      screen.getByRole("button", { name: locale === "en" ? "Try again" : "Thử lại" }),
    ).toBeInTheDocument();
    mock.locale = "en";
  });
  it("does not retry an uncertain provider result", () => {
    mount(question({ state: "failed", reason: "provider_unclear" }));
    expect(screen.queryByRole("button", { name: "Try again" })).toBeNull();
    expect(screen.getByText(/still being checked/)).toBeInTheDocument();
  });
  it("limits export to reports and distinguishes clipboard failure", async () => {
    mock.client.askMarkdown.mockResolvedValue({ name: "a.md", text: "answer" });
    Object.defineProperty(navigator, "clipboard", {
      configurable: true,
      value: { writeText: vi.fn().mockRejectedValue(new Error()) },
    });
    mount(question());
    fireEvent.click(screen.getByRole("button", { name: "Copy as Markdown" }));
    await waitFor(() => expect(screen.getByRole("alert")).toHaveTextContent(/clipboard/i));
  });
});
export { question, mock };
it("does not offer Markdown export for ordinary answers", () => {
  mount(question({ kind: "quick" }));
  expect(screen.queryByRole("button", { name: "Copy as Markdown" })).toBeNull();
  expect(screen.queryByRole("button", { name: "Download .md" })).toBeNull();
});
it("reports a missing answer separately from clipboard failure", async () => {
  mock.client.askMarkdown.mockRejectedValueOnce(new Error());
  mount(question());
  fireEvent.click(screen.getByRole("button", { name: "Copy as Markdown" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("The answer is no longer available.");
});
it("explains uncertain provider usage in Vietnamese without retry", () => {
  mock.locale = "vi";
  mount(question({ state: "failed", reason: "provider_unclear" }));
  expect(screen.getByText(/vẫn đang được kiểm tra/)).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Thử lại" })).toBeNull();
  mock.locale = "en";
});
it.each(["no_account", "needs_signin", "key", "money", "model_missing", "model_off"])(
  "links %s failure to CLI accounts",
  (reason) => {
    mount(question({ state: "failed", reason }));
    expect(screen.getByRole("link", { name: "Accounts & models" })).toHaveAttribute(
      "href",
      "/workspace/runtime",
    );
  },
);

it("explains a queued busy account without an error", () => {
  mount(question({ state: "queued", reason: "busy" }));
  expect(screen.getByRole("status")).toHaveTextContent("Waiting for an available account");
  expect(screen.queryByRole("alert")).toBeNull();
});

it("explains that either a signed-in account or API key is needed", async () => {
  const { reasonMessage } = await import("./messages");
  expect(reasonMessage("no_account", "vi")).toBe(
    "Chưa có tài khoản nào đăng nhập và chưa có API key. Thêm ở Tài khoản và model.",
  );
  expect(reasonMessage("no_account", "en")).toBe(
    "No account is signed in and no API key is configured. Add one in Accounts & models.",
  );
});
