import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { StudioProvider } from "@/lib/studio-provider";
import { createHarness } from "@/lib/fixture/test-harness";
import { RegistrySuggestionsPanel } from "./registry-suggestions-panel";
import { suggestionProblem } from "./suggestion-messages";

function setup(options: { locale?: "en" | "vi"; hasDraft?: boolean } = {}) {
  const h = createHarness();
  const onCount = vi.fn();
  const onDraftCreated = vi.fn();
  const view = (stageId = "implement") => (
    <StudioProvider client={h.client}>
      <RegistrySuggestionsPanel
        stageId={stageId}
        locale={options.locale ?? "en"}
        hasDraft={options.hasDraft ?? false}
        onCount={onCount}
        onDraftCreated={onDraftCreated}
      />
    </StudioProvider>
  );
  return { h, onCount, onDraftCreated, view };
}

it("shows and counts the list, and creates a draft", async () => {
  const s = setup();
  render(s.view());
  expect(await screen.findByText("Make the handoff clearer.")).toBeVisible();
  expect(s.onCount).toHaveBeenLastCalledWith(2);
  fireEvent.click(screen.getAllByRole("button", { name: "Create draft" })[0]);
  await waitFor(() => expect(s.onDraftCreated).toHaveBeenCalledTimes(1));
});

it("loads another page and counts only when complete", async () => {
  const s = setup();
  const page = await s.h.client.agentSuggestions({ stage: "implement" });
  s.h.client.agentSuggestions = async ({ cursor }) =>
    cursor
      ? { items: page.items.slice(1), nextCursor: null }
      : { items: page.items.slice(0, 1), nextCursor: "next" };
  render(s.view());
  fireEvent.click(await screen.findByRole("button", { name: "Show more" }));
  expect(
    await screen.findByText("Codex passed 11 of 12 runs; Claude passed 7 of 12. Medium-risk tasks."),
  ).toBeVisible();
  expect(s.onCount).toHaveBeenLastCalledWith(2);
});

it("retries a failed read", async () => {
  const s = setup();
  const read = s.h.client.agentSuggestions;
  let calls = 0;
  s.h.client.agentSuggestions = async (input) => {
    if (++calls === 1) throw new Error();
    return read(input);
  };
  render(s.view());
  expect(await screen.findByRole("alert")).toHaveTextContent("Could not load suggestions.");
  fireEvent.click(screen.getByRole("button", { name: "Try again" }));
  expect(await screen.findByText("Make the handoff clearer.")).toBeVisible();
});

it("dismisses and reloads", async () => {
  const s = setup();
  render(s.view());
  fireEvent.click((await screen.findAllByRole("button", { name: "Dismiss" }))[0]);
  await waitFor(() => expect(screen.queryByText("Make the handoff clearer.")).not.toBeInTheDocument());
  expect(s.onCount).toHaveBeenLastCalledWith(1);
});

it.each(["stale", "not_found"] as const)("reloads on %s", async (kind) => {
  const s = setup();
  const read = vi.fn(s.h.client.agentSuggestions);
  s.h.client.agentSuggestions = read;
  s.h.client.dismissSuggestion = async () => (kind === "stale" ? { kind, currentRevision: 2 } : { kind });
  render(s.view());
  fireEvent.click((await screen.findAllByRole("button", { name: "Dismiss" }))[0]);
  expect(await screen.findByRole("alert")).toHaveTextContent(
    "This suggestion changed. The list was read again.",
  );
  await waitFor(() => expect(read).toHaveBeenCalledTimes(2));
});

it("shows a refusal sentence", async () => {
  const s = setup();
  s.h.client.dismissSuggestion = async () => ({ kind: "refused", code: "evidence_unavailable" });
  render(s.view());
  fireEvent.click((await screen.findAllByRole("button", { name: "Dismiss" }))[0]);
  expect(await screen.findByRole("alert")).toHaveTextContent(suggestionProblem("evidence_unavailable", "en"));
});

it("resends the lost command with the same key", async () => {
  const s = setup();
  const original = s.h.client.dismissSuggestion;
  const keys: string[] = [];
  s.h.client.dismissSuggestion = async (input) => {
    keys.push(input.key);
    return keys.length === 1 ? { kind: "result_unknown" } : original(input);
  };
  render(s.view());
  fireEvent.click((await screen.findAllByRole("button", { name: "Dismiss" }))[0]);
  fireEvent.click(await screen.findByRole("button", { name: "Send again" }));
  await waitFor(() => expect(keys).toHaveLength(2));
  expect(keys[0]).toBe(keys[1]);
});

it("disables actions when a draft exists, in Vietnamese", async () => {
  const s = setup({ locale: "vi", hasDraft: true });
  render(s.view());
  expect(await screen.findByText("Stage này đã có bản nháp. Hãy duyệt hoặc bỏ bản đó trước.")).toBeVisible();
  expect((await screen.findAllByRole("button", { name: "Tạo bản nháp" }))[0]).toBeDisabled();
});

it("drops a slow response from the previous stage", async () => {
  const s = setup();
  const page = await s.h.client.agentSuggestions({ stage: "implement" });
  let resolve!: (value: typeof page) => void;
  s.h.client.agentSuggestions = async ({ stage }) =>
    stage === "old"
      ? new Promise((r) => {
          resolve = r;
        })
      : page;
  const { rerender } = render(s.view("old"));
  await waitFor(() => expect(resolve).toBeTypeOf("function"));
  rerender(s.view());
  expect(await screen.findByText("Make the handoff clearer.")).toBeVisible();
  await act(async () => {
    resolve({ items: [], nextCursor: null });
  });
  await waitFor(() => expect(screen.getByText("Make the handoff clearer.")).toBeVisible());
});

it("does not say there are no suggestions while the first page is loading", async () => {
  const s = setup();
  s.h.client.agentSuggestions = () => new Promise(() => {});
  render(s.view());
  expect(await screen.findByText("Loading suggestions…")).toBeVisible();
  expect(screen.queryByText("No suggestions for this stage")).not.toBeInTheDocument();
});
