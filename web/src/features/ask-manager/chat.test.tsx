import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { StrictMode } from "react";
import { LocaleProvider } from "@/lib/i18n/provider";
import { StudioProvider } from "@/lib/studio-provider";
import { createFixtureClient } from "@/lib/fixture/fixture-client";
import { AskProvider, useAsk } from "./ask-provider";

function Open() {
  const { openAsk } = useAsk();
  return (
    <>
      <button onClick={() => openAsk()}>Open assistant</button>
      <button onClick={() => openAsk({ ask: { kind: "chat", text: "Initial question", screen: "manager" } })}>
        Open request
      </button>
      <button onClick={() => openAsk({ draftStage: { id: "plan", name: "Plan" } })}>Open draft</button>
      <button onClick={() => openAsk({ draftStage: { id: "intake", name: "Intake" } })}>Open intake</button>
    </>
  );
}
function Leaving() {
  const { isOpen, openAsk } = useAsk();
  return (
    <>
      <button data-ask-button>Side bar button</button>
      {!isOpen && <button onClick={() => openAsk()}>Open assistant</button>}
    </>
  );
}
function setup(
  configure?: (client: ReturnType<typeof createFixtureClient>) => void,
  strict = false,
  page = <Open />,
) {
  const values = new Map<string, string>();
  const client = createFixtureClient({
    storage: {
      getItem: (k) => values.get(k) ?? null,
      setItem: (k, v) => {
        values.set(k, v);
      },
    },
    locks: { request: async (_n, cb) => cb() },
    clock: () => new Date().toISOString(),
    id: () => crypto.randomUUID(),
    online: () => true,
    onStorage: () => () => {},
  });
  configure?.(client);
  const content = (
    <LocaleProvider>
      <StudioProvider client={client}>
        <AskProvider>{page}</AskProvider>
      </StudioProvider>
    </LocaleProvider>
  );
  return { client, view: render(strict ? <StrictMode>{content}</StrictMode> : content) };
}

it("keeps the chat after close and reopen", async () => {
  setup();
  fireEvent.click(screen.getByRole("button", { name: "Open assistant" }));
  await waitFor(() => expect(screen.getByRole("button", { name: "Cost this week" })).toBeEnabled());
  fireEvent.click(screen.getByRole("button", { name: "Cost this week" }));
  await screen.findByRole("button", { name: "New chat" });
  fireEvent.click(screen.getByRole("button", { name: "Close" }));
  fireEvent.click(screen.getByRole("button", { name: "Open assistant" }));
  expect(screen.getByRole("button", { name: "New chat" })).toBeInTheDocument();
});

it("opens a new chat with independent project selection and closes on Escape", async () => {
  setup();
  screen.getByRole("button", { name: "Open assistant" }).focus();
  fireEvent.click(screen.getByRole("button", { name: "Open assistant" }));
  expect(await screen.findByRole("heading", { name: "Ask Manager" })).toHaveFocus();
  expect(screen.getByLabelText("Project")).toHaveValue("");
  await waitFor(() => expect(screen.getByRole("button", { name: "Cost this week" })).toBeEnabled());
  fireEvent.keyDown(document, { key: "Escape" });
  expect(screen.queryByRole("heading", { name: "Ask Manager" })).not.toBeInTheDocument();
  await waitFor(() => expect(screen.getByRole("button", { name: "Open assistant" })).toHaveFocus());
});

it("keeps zero-token actions available when the API key is missing", async () => {
  setup((client) => {
    client.askState = async () => ({
      cheap: { ready: false, code: "no_account", returnsAt: null },
      strong: { ready: false, code: "no_account", returnsAt: null },
      fund: { used: 0, held: 0, limit: 200000 },
    });
  });
  fireEvent.click(screen.getByRole("button", { name: "Open assistant" }));
  expect(
    await screen.findByRole("heading", { name: "Sign in to an account or add an API key" }),
  ).toBeInTheDocument();
  expect(screen.getByRole("link", { name: "Open Accounts & models" })).toHaveAttribute(
    "href",
    "/workspace/runtime",
  );
  expect(screen.getByLabelText("Your question")).toBeDisabled();
  expect(screen.getByRole("button", { name: "Summarize today" })).toBeDisabled();
  fireEvent.click(screen.getByRole("button", { name: "Cost this week" }));
  expect(await screen.findByRole("button", { name: "New chat" })).toBeInTheDocument();
});

it("sends a request once in StrictMode and shows its answer", async () => {
  let start!: ReturnType<typeof vi.spyOn>;
  setup((client) => {
    start = vi.spyOn(client, "startAsk");
  }, true);
  fireEvent.click(screen.getByRole("button", { name: "Open request" }));
  await waitFor(() => expect(start).toHaveBeenCalledTimes(1));
  expect(await screen.findByText("Initial question")).toBeInTheDocument();
});
it("restores refused text", async () => {
  setup((client) => {
    client.startAsk = async () => ({ kind: "refused", code: "budget_day" });
  });
  fireEvent.click(screen.getByRole("button", { name: "Open assistant" }));
  const input = screen.getByLabelText("Your question");
  await waitFor(() => expect(input).toBeEnabled());
  fireEvent.change(input, { target: { value: "My question" } });
  fireEvent.click(screen.getByRole("button", { name: "Send" }));
  await waitFor(() => expect(input).toHaveValue("My question"));
});
it("keeps input on new chat", async () => {
  setup();
  fireEvent.click(screen.getByRole("button", { name: "Open assistant" }));
  await waitFor(() => expect(screen.getByRole("button", { name: "Cost this week" })).toBeEnabled());
  fireEvent.click(screen.getByRole("button", { name: "Cost this week" }));
  await screen.findByRole("button", { name: "New chat" });
  const input = screen.getByLabelText("Your question");
  fireEvent.change(input, { target: { value: "Keep this" } });
  fireEvent.click(screen.getByRole("button", { name: "New chat" }));
  expect(input).toHaveValue("Keep this");
  expect(screen.queryByRole("button", { name: "New chat" })).not.toBeInTheDocument();
});
it("sends Enter only when not composing or shifted", async () => {
  let start!: ReturnType<typeof vi.spyOn>;
  setup((client) => {
    start = vi.spyOn(client, "startAsk");
  });
  fireEvent.click(screen.getByRole("button", { name: "Open assistant" }));
  const input = screen.getByLabelText("Your question");
  await waitFor(() => expect(input).toBeEnabled());
  fireEvent.change(input, { target: { value: "Question" } });
  fireEvent.keyDown(input, { key: "Enter", shiftKey: true });
  fireEvent.keyDown(input, { key: "Enter", isComposing: true });
  expect(start).not.toHaveBeenCalled();
  fireEvent.keyDown(input, { key: "Enter" });
  await waitFor(() => expect(start).toHaveBeenCalledTimes(1));
});
it("keeps focus in the input after sending a draft", async () => {
  setup();
  fireEvent.click(screen.getByRole("button", { name: "Open draft" }));
  const input = screen.getByLabelText("Your question");
  await waitFor(() => expect(input).toBeEnabled());
  await waitFor(() => expect(input).toHaveFocus());
  fireEvent.change(input, { target: { value: "Draft question" } });
  fireEvent.keyDown(input, { key: "Enter" });
  await waitFor(() => expect(screen.getByText("Draft question")).toBeInTheDocument());
  expect(input).toHaveFocus();
});

it("sends a draft with its registry screen", async () => {
  let start!: ReturnType<typeof vi.spyOn>;
  setup((client) => {
    start = vi.spyOn(client, "startAsk");
  });
  fireEvent.click(screen.getByRole("button", { name: "Open draft" }));
  const input = screen.getByLabelText("Your question");
  await waitFor(() => expect(input).toBeEnabled());
  fireEvent.change(input, { target: { value: "Draft" } });
  fireEvent.click(screen.getByRole("button", { name: "Send" }));
  await waitFor(() =>
    expect(start).toHaveBeenCalledWith(
      expect.objectContaining({ kind: "draft", screen: "registry:plan", text: "Draft" }),
    ),
  );
});
it("starts a new chat for a request", async () => {
  setup();
  fireEvent.click(screen.getByRole("button", { name: "Open assistant" }));
  await waitFor(() => expect(screen.getByRole("button", { name: "Cost this week" })).toBeEnabled());
  fireEvent.click(screen.getByRole("button", { name: "Cost this week" }));
  await screen.findByRole("button", { name: "New chat" });
  fireEvent.click(screen.getByRole("button", { name: "Open request" }));
  expect(await screen.findByText("Initial question")).toBeInTheDocument();
  expect(screen.queryByText("Cost this week", { selector: "article p" })).not.toBeInTheDocument();
});
it("does not close on composing Escape", () => {
  setup();
  fireEvent.click(screen.getByRole("button", { name: "Open assistant" }));
  fireEvent.keyDown(document, { key: "Escape", isComposing: true });
  expect(screen.getByRole("heading", { name: "Ask Manager" })).toBeInTheDocument();
});

it("sends again true for a reused answer", async () => {
  let more!: ReturnType<typeof vi.spyOn>;
  setup((client) => {
    more = vi.spyOn(client, "askMore");
  });
  fireEvent.click(screen.getByRole("button", { name: "Open assistant" }));
  const input = screen.getByLabelText("Your question");
  await waitFor(() => expect(input).toBeEnabled());
  fireEvent.change(input, { target: { value: "Project status" } });
  fireEvent.click(screen.getByRole("button", { name: "Send" }));
  fireEvent.click(await screen.findByRole("button", { name: "Ask again" }));
  await waitFor(() =>
    expect(more).toHaveBeenCalledWith(
      expect.objectContaining({ text: "Project status", kind: "chat", again: true }),
    ),
  );
});

it("announces each quick answer separately", async () => {
  setup();
  fireEvent.click(screen.getByRole("button", { name: "Open assistant" }));
  const quick = screen.getByRole("button", { name: "Cost this week" });
  await waitFor(() => expect(quick).toBeEnabled());
  fireEvent.click(quick);
  const first = await screen.findByText("Answer ready");
  await waitFor(() => expect(quick).toBeEnabled());
  fireEvent.click(quick);
  await waitFor(() => expect(screen.getByText("Answer ready")).not.toBe(first));
});

it("closes on wide screens only when focus is inside", () => {
  vi.stubGlobal("matchMedia", () => ({
    matches: true,
    addEventListener: () => {},
    removeEventListener: () => {},
  }));
  setup();
  const opener = screen.getByRole("button", { name: "Open assistant" });
  fireEvent.click(opener);
  opener.focus();
  fireEvent.keyDown(document, { key: "Escape" });
  expect(screen.getByRole("heading", { name: "Ask Manager" })).toBeInTheDocument();
  screen.getByRole("heading", { name: "Ask Manager" }).focus();
  fireEvent.keyDown(document, { key: "Escape" });
  expect(screen.queryByRole("heading", { name: "Ask Manager" })).not.toBeInTheDocument();
  vi.unstubAllGlobals();
});

it("shows owner-only message after refusal", async () => {
  setup((client) => {
    client.startAsk = async () => ({ kind: "refused", code: "owner_required" });
  });
  fireEvent.click(screen.getByRole("button", { name: "Open assistant" }));
  const input = screen.getByLabelText("Your question");
  await waitFor(() => expect(input).toBeEnabled());
  fireEvent.change(input, { target: { value: "Question" } });
  fireEvent.click(screen.getByRole("button", { name: "Send" }));
  expect(await screen.findByText("Only the owner can send questions.")).toBeInTheDocument();
  expect(screen.queryByLabelText("Your question")).not.toBeInTheDocument();
});
it("retries reading unavailable state", async () => {
  setup((client) => {
    const original = client.askState;
    client.askState = vi.fn().mockRejectedValueOnce(new Error()).mockImplementation(original);
  });
  fireEvent.click(screen.getByRole("button", { name: "Open assistant" }));
  expect(await screen.findByText("Could not read Ask Manager status.")).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "Try again" }));
  await waitFor(() => expect(screen.getByLabelText("Your question")).toBeEnabled());
});
it("uses strong readiness for plan drafts", async () => {
  setup((client) => {
    client.askState = async () => ({
      cheap: { ready: true, code: null, returnsAt: null },
      strong: { ready: false, code: "no_account", returnsAt: null },
      fund: { used: 0, held: 0, limit: 200000 },
    });
  });
  fireEvent.click(screen.getByRole("button", { name: "Open draft" }));
  expect(
    await screen.findByRole("heading", { name: "Sign in to an account or add an API key" }),
  ).toBeInTheDocument();
  expect(screen.getByRole("link", { name: "Open Accounts & models" })).toHaveAttribute(
    "href",
    "/workspace/runtime",
  );
  expect(screen.getByLabelText("Your question")).toBeDisabled();
});

it("uses cheap readiness for other registry drafts", async () => {
  setup((client) => {
    client.askState = async () => ({
      cheap: { ready: false, code: "no_account", returnsAt: null },
      strong: { ready: true, code: null, returnsAt: null },
      fund: { used: 0, held: 0, limit: 200000 },
    });
  });
  fireEvent.click(screen.getByRole("button", { name: "Open intake" }));
  expect(
    await screen.findByRole("heading", { name: "Sign in to an account or add an API key" }),
  ).toBeInTheDocument();
  expect(screen.getByRole("link", { name: "Open Accounts & models" })).toHaveAttribute(
    "href",
    "/workspace/runtime",
  );
  expect(screen.getByLabelText("Your question")).toBeDisabled();
});
it("project change starts a new chat and keeps input", async () => {
  setup((client) => {
    client.listProjects = async () => [{ projectId: "one", name: "One" }];
  });
  fireEvent.click(screen.getByRole("button", { name: "Open assistant" }));
  await waitFor(() => expect(screen.getByRole("option", { name: "One" })).toBeInTheDocument());
  fireEvent.click(screen.getByRole("button", { name: "Cost this week" }));
  await screen.findByRole("button", { name: "New chat" });
  const input = screen.getByLabelText("Your question");
  fireEvent.change(input, { target: { value: "Keep text" } });
  fireEvent.change(screen.getByLabelText("Project"), { target: { value: "one" } });
  expect(input).toHaveValue("Keep text");
  expect(screen.queryByRole("button", { name: "New chat" })).not.toBeInTheDocument();
});

it("keeps unknown results out of input and retries with the same key", async () => {
  let start!: ReturnType<typeof vi.spyOn>;
  setup((client) => {
    start = vi
      .spyOn(client, "startAsk")
      .mockResolvedValueOnce({ kind: "result_unknown" })
      .mockResolvedValue({ kind: "refused", code: "budget_day" });
  });
  fireEvent.click(screen.getByRole("button", { name: "Open assistant" }));
  const input = screen.getByLabelText("Your question");
  await waitFor(() => expect(input).toBeEnabled());
  fireEvent.change(input, { target: { value: "Question" } });
  fireEvent.click(screen.getByRole("button", { name: "Send" }));
  const retry = await screen.findByRole("button", { name: "Try again" });
  expect(input).toHaveValue("");
  fireEvent.click(retry);
  await waitFor(() => expect(start).toHaveBeenCalledTimes(2));
  expect(start.mock.calls[0][0].key).toBe(start.mock.calls[1][0].key);
});
it("shows the quota return time", async () => {
  setup((client) => {
    client.askState = async () => ({
      cheap: { ready: false, code: "budget_day", returnsAt: "2026-12-28T00:00:00Z" },
      strong: { ready: false, code: "budget_day", returnsAt: "2026-12-28T00:00:00Z" },
      fund: { used: 0, held: 0, limit: 200000 },
    });
  });
  fireEvent.click(screen.getByRole("button", { name: "Open assistant" }));
  const date = new Date("2026-12-28T00:00:00Z").toLocaleString("en-US");
  expect(
    await screen.findByText(new RegExp(date.replace(/[.*+?^${}()|[\]\\]/g, "\\$&"))),
  ).toBeInTheDocument();
});

it("gives the focus to the side bar button when the opener is gone", async () => {
  setup(undefined, false, <Leaving />);
  const opener = screen.getByRole("button", { name: "Open assistant" });
  opener.focus();
  fireEvent.click(opener);
  fireEvent.click(screen.getByRole("button", { name: "Close" }));
  await waitFor(() => expect(screen.getByRole("button", { name: "Side bar button" })).toHaveFocus());
});

it("shows the empty chat introduction", async () => {
  setup();
  fireEvent.click(screen.getByRole("button", { name: "Open assistant" }));
  expect(await screen.findByRole("heading", { name: "What do you want to know?" })).toBeInTheDocument();
  expect(screen.getByText(/I read requests, failures, cost/)).toBeInTheDocument();
});

it("links the daily limit notice to Cost", async () => {
  setup((client) => {
    client.askState = async () => ({
      cheap: { ready: true, code: null, returnsAt: null },
      strong: { ready: true, code: null, returnsAt: null },
      fund: { used: 200000, held: 0, limit: 200000 },
    });
  });
  fireEvent.click(screen.getByRole("button", { name: "Open assistant" }));
  expect(await screen.findByRole("heading", { name: "Today's chat limit is used up" })).toBeInTheDocument();
  expect(screen.getByRole("link", { name: "Change the limit in Cost" })).toHaveAttribute("href", "/cost");
});

it("shows the draft model and cancels only the draft", async () => {
  setup();
  fireEvent.click(screen.getByRole("button", { name: "Open draft" }));
  expect(await screen.findByText("Uses the strong model")).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
  expect(screen.queryByText("Uses the strong model")).not.toBeInTheDocument();
  expect(screen.getByRole("heading", { name: "Ask Manager" })).toBeInTheDocument();
});

it("shows the Vietnamese empty state and light draft label", async () => {
  localStorage.setItem("aegisflow.locale", "vi");
  try {
    setup();
    fireEvent.click(screen.getByRole("button", { name: "Open assistant" }));
    expect(await screen.findByRole("heading", { name: "Bạn muốn biết điều gì?" })).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Đóng" }));
    fireEvent.click(screen.getByRole("button", { name: "Open intake" }));
    expect(screen.getByText("Dùng model nhẹ")).toBeInTheDocument();
  } finally {
    localStorage.removeItem("aegisflow.locale");
  }
});

it("allows questions while the account is busy and identifies the model", async () => {
  setup((client) => {
    client.askState = async () => ({
      cheap: {
        ready: false,
        code: "busy",
        returnsAt: null,
        kind: "subscription",
        account: "Claude 1",
        model: "claude-haiku-5-5",
      },
      strong: { ready: false, code: "busy", returnsAt: null },
      fund: { used: 0, held: 0, limit: 200000 },
    });
  });
  fireEvent.click(screen.getByRole("button", { name: "Open assistant" }));
  expect(
    await screen.findByText(
      "Waiting for an available account. Stages have priority; your question will run automatically.",
    ),
  ).toBeInTheDocument();
  expect(screen.getByText("Answers using Claude 1 · claude-haiku-5-5")).toBeInTheDocument();
  expect(screen.getByLabelText("Your question")).toBeEnabled();
});
