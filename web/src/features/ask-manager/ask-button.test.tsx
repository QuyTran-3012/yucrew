import { fireEvent, render, screen } from "@testing-library/react";
import { beforeEach, expect, it, vi } from "vitest";
import { AskButton } from "./ask-button";

const openAsk = vi.fn();
let available = true;
vi.mock("./ask-provider", () => ({ useOptionalAsk: () => (available ? { openAsk } : null) }));
beforeEach(() => {
  available = true;
  openAsk.mockClear();
});
it("hides without a provider", () => {
  available = false;
  render(<AskButton locale="en" action="today" />);
  expect(screen.queryByRole("button")).toBeNull();
});
it.each([
  ["en", "Explain this error: Workers"],
  ["vi", "Giải thích lỗi này: Workers"],
] as const)("opens the localized error request in %s", (locale, text) => {
  render(<AskButton locale={locale} action="error" name="Workers" />);
  fireEvent.click(screen.getByRole("button", { name: text }));
  expect(openAsk).toHaveBeenCalledWith({
    projectId: null,
    ask: { kind: "explain", screen: "manager", text },
  });
});
it("disables a role without runs", () => {
  render(<AskButton locale="en" action="role" name="Tester" disabled />);
  expect(screen.getByRole("button", { name: "Why did this change?: Tester" })).toBeDisabled();
});

it("opens today's summary for all projects", () => {
  render(<AskButton locale="en" action="today" />);
  fireEvent.click(screen.getByRole("button", { name: "Summarize today" }));
  expect(openAsk).toHaveBeenCalledWith({
    projectId: null,
    ask: { kind: "chat", screen: "manager", text: "Summarize today" },
  });
});
it("opens the role request with the selected project", () => {
  render(<AskButton locale="en" action="role" name="Tester" projectId="p" />);
  fireEvent.click(screen.getByRole("button", { name: "Why did this change?: Tester" }));
  expect(openAsk).toHaveBeenCalledWith({
    projectId: "p",
    ask: { kind: "explain", screen: "fleet", text: "Why did this change? Tester" },
  });
});
it("opens a draft explanation without its contents", () => {
  render(<AskButton locale="en" action="changes" stageId="plan" name="Plan" />);
  fireEvent.click(screen.getByRole("button", { name: "Explain changes" }));
  expect(openAsk).toHaveBeenCalledWith({
    projectId: null,
    ask: { kind: "explain", screen: "registry:plan", text: "Explain the draft of Plan" },
  });
});
it("opens drafting for the stage", () => {
  render(<AskButton locale="en" action="draft" stageId="plan" name="Plan" />);
  fireEvent.click(screen.getByRole("button", { name: "Draft with AI" }));
  expect(openAsk).toHaveBeenCalledWith({ projectId: null, draftStage: { id: "plan", name: "Plan" } });
});
