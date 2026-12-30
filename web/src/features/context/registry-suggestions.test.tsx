import { render, screen, fireEvent } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { createHarness } from "@/lib/fixture/test-harness";
import { RegistrySuggestions } from "./registry-suggestions";
import { suggestionMessages } from "./suggestion-messages";

describe("RegistrySuggestions", () => {
  it("hides rejected secret content and displays the empty state", () => {
    const secret = ["private", "content"].join("-");
    render(
      <RegistrySuggestions
        items={[
          {
            id: "1",
            revision: 1,
            etag: '"1"',
            stage: "implement",
            role: "developer",
            item: "prompt",
            change: { text: secret },
            reason: secret,
            state: "rejected",
            rejectCode: "secret",
            projectName: "A",
            evidence: [],
            evidenceCount: 0,
            draftId: null,
          },
        ]}
        hasMore={false}
        disabled={false}
        locale="en"
        onMore={vi.fn()}
        onDraft={vi.fn()}
        onDismiss={vi.fn()}
      />,
    );
    expect(screen.getByText("No suggestions for this stage")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: /Show 1 rejected/ }));
    expect(screen.queryByText(secret)).toBeNull();
    expect(screen.queryByRole("button", { name: "Create draft" })).toBeNull();
  });
});

it.each(["en", "vi"] as const)("shows states and rejection reasons in %s", (locale) => {
  const base = {
    id: "base",
    revision: 1,
    etag: '"1"',
    stage: "implement",
    role: "developer",
    item: "cli_order",
    change: { value: ["codex", "claude"] },
    reason: "reason",
    state: "open",
    rejectCode: null,
    projectName: null,
    evidence: [{ kind: "statistics", id: "e", time: "2026-12-25T00:00:00Z" }],
    evidenceCount: 10,
    draftId: null,
  };
  const codes = ["secret", "size", "instruction", "protected", "unknown_skill", "future_code"];
  const items = [
    base,
    { ...base, id: "drafted", state: "drafted" },
    { ...base, id: "stale", state: "stale" },
    { ...base, id: "dismissed", state: "dismissed" },
    ...codes.map((code) => ({ ...base, id: code, state: "rejected", rejectCode: code })),
  ];
  const onDraft = vi.fn();
  const onDismiss = vi.fn();
  render(
    <RegistrySuggestions
      items={items}
      hasMore
      disabled={false}
      locale={locale}
      onMore={vi.fn()}
      onDraft={onDraft}
      onDismiss={onDismiss}
    />,
  );
  expect(screen.getAllByText(/Codex → Claude/).length).toBeGreaterThan(0);
  expect(screen.getByText(locale === "en" ? "Draft created" : "Đã tạo nháp")).toBeTruthy();
  expect(
    screen.getByText(locale === "en" ? "Made for an earlier version" : "Dành cho phiên bản trước"),
  ).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: locale === "en" ? "Create draft" : "Tạo bản nháp" }));
  fireEvent.click(screen.getByRole("button", { name: locale === "en" ? "Dismiss" : "Bỏ qua" }));
  expect(onDraft).toHaveBeenCalledWith(base);
  expect(onDismiss).toHaveBeenCalledWith(base);
  fireEvent.click(
    screen.getByRole("button", {
      name: locale === "en" ? "Show 6 rejected suggestions" : "Xem 6 đề xuất bị loại",
    }),
  );
  expect(screen.getByText("future_code")).toBeTruthy();
  for (const message of Object.values(suggestionMessages[locale].rejects))
    expect(screen.getByText(message)).toBeTruthy();
  expect(screen.getAllByText(locale === "en" ? "Rejected" : "Bị loại")).toHaveLength(6);
});

it.each(["en", "vi"] as const)("disables commands and explains every problem in %s", async (locale) => {
  const { suggestionMessages, suggestionProblem } = await import("./suggestion-messages");
  const item = {
    id: "open",
    revision: 1,
    etag: '"1"',
    stage: "implement",
    role: "developer",
    item: "prompt",
    change: { text: "change" },
    reason: "reason",
    state: "open",
    rejectCode: null,
    projectName: "Atlas",
    evidence: [],
    evidenceCount: 1,
    draftId: null,
  };
  render(
    <RegistrySuggestions
      items={[item]}
      hasMore={false}
      disabled
      locale={locale}
      onMore={vi.fn()}
      onDraft={vi.fn()}
      onDismiss={vi.fn()}
    />,
  );
  expect(screen.getByRole("button", { name: suggestionMessages[locale].draft })).toBeDisabled();
  expect(screen.getByRole("button", { name: suggestionMessages[locale].dismiss })).toBeDisabled();
  expect(screen.getByText(/Atlas/)).toBeTruthy();
  for (const [code, message] of Object.entries(suggestionMessages[locale].problems))
    expect(suggestionProblem(code, locale)).toBe(message);
});

it("describes skills, CLI order and rejected text in words", () => {
  const base = {
    revision: 1,
    etag: "e",
    stage: "implement",
    role: "developer",
    reason: null,
    rejectCode: null,
    projectName: null,
    evidence: [{ kind: "statistics", id: "r", time: "2026-12-25T00:00:00Z" }],
    evidenceCount: 10,
    draftId: null,
  };
  render(
    <RegistrySuggestions
      items={[
        { ...base, id: "a", item: "skills", state: "open", change: { skill: "tdd", action: "remove" } },
        { ...base, id: "b", item: "cli_order", state: "open", change: { value: ["codex", "claude"] } },
        { ...base, id: "c", item: "prompt", state: "rejected", rejectCode: "size", change: { text: "Long" } },
      ]}
      hasMore={false}
      disabled={false}
      locale="en"
      onMore={() => {}}
      onDraft={() => {}}
      onDismiss={() => {}}
    />,
  );
  expect(screen.getByRole("heading", { name: "Change optional skills: Turn off: tdd" })).toBeInTheDocument();
  expect(screen.getByRole("heading", { name: "Change CLI order: Codex → Claude" })).toBeInTheDocument();
  expect(screen.getAllByText(/Evidence: 10 · Run/)).toHaveLength(2);
  fireEvent.click(screen.getByRole("button", { name: "Show 1 rejected suggestion" }));
  expect(screen.getByText("Long")).toBeInTheDocument();
});

it.each([
  [{ rule: "tier", risk: null, sample: 12, passed: 6 }, "Only 6 of 12 runs passed."],
  [
    { rule: "tokens", risk: "high", sample: 20, passed: 9, limit: 60000, nearLimit: 5 },
    "5 of 20 runs used at least 95% of the limit of 60,000 tokens. High-risk tasks.",
  ],
])("explains a statistics suggestion with its numbers", async (stats, sentence) => {
  const page = await createHarness().client.agentSuggestions({ stage: "implement" });
  const item = page.items.find((entry) => entry.id === "statistics")!;
  render(
    <RegistrySuggestions
      items={[{ ...item, item: "model_tier", change: { value: "strong", stats } }]}
      hasMore={false}
      disabled={false}
      locale="en"
      onMore={() => {}}
      onDraft={() => {}}
      onDismiss={() => {}}
    />,
  );
  expect(screen.getByText(sentence)).toBeVisible();
});
