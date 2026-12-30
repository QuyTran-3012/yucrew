import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { LocaleProvider } from "@/lib/i18n/provider";
import { StudioProvider } from "@/lib/studio-provider";
import { createFixtureClient } from "@/lib/fixture/fixture-client";
import { AskProvider, useAsk } from "./ask-provider";

function Open() {
  const { openAsk } = useAsk();
  return <button onClick={() => openAsk()}>Open assistant</button>;
}
function setup() {
  const client = createFixtureClient({
    storage: { getItem: () => null, setItem: () => {} },
    locks: { request: async (_n, cb) => cb() },
    clock: () => new Date().toISOString(),
    id: () => crypto.randomUUID(),
    online: () => true,
    onStorage: () => () => {},
  });
  render(
    <LocaleProvider>
      <StudioProvider client={client}>
        <AskProvider>
          <Open />
        </AskProvider>
      </StudioProvider>
    </LocaleProvider>,
  );
  fireEvent.click(screen.getByRole("button", { name: "Open assistant" }));
  return client;
}
it("opens history and deletes the open conversation after confirmation, returning focus", async () => {
  const client = setup();
  fireEvent.click(screen.getByRole("button", { name: "History" }));
  expect(await screen.findByText("Not available any more")).toBeInTheDocument();
  expect(screen.getByText("Chats are deleted after 30 days.")).toBeInTheDocument();
  const row = screen.getByText("Project status").closest("li")!;
  fireEvent.click(within(row).getByRole("button", { name: "Open: Project status" }));
  expect(await screen.findByRole("region", { name: "Conversation" })).toHaveTextContent("Project status");
  fireEvent.click(screen.getByRole("button", { name: "History" }));
  const rowAgain = (await screen.findByText("Project status")).closest("li")!;
  const first = within(rowAgain).getByRole("button", { name: "Delete: Project status" });
  fireEvent.click(first);
  // Nhấn đúp không được thành xác nhận: nút xác nhận là nút khác, con trỏ ở Keep.
  expect(first).not.toBeInTheDocument();
  expect(within(rowAgain).getByRole("button", { name: "Keep" })).toHaveFocus();
  expect(within(rowAgain).getByText("Delete this chat?")).toBeInTheDocument();
  fireEvent.click(within(rowAgain).getByRole("button", { name: "Keep" }));
  const again = within(rowAgain).getByRole("button", { name: "Delete: Project status" });
  expect(again).toHaveFocus();
  fireEvent.click(again);
  fireEvent.click(within(rowAgain).getByRole("button", { name: "Delete" }));
  await waitFor(() => expect(screen.queryByText("Project status")).not.toBeInTheDocument());
  expect(screen.getByRole("heading", { name: "Ask Manager" })).toHaveFocus();
  fireEvent.click(screen.getByRole("button", { name: "Chat" }));
  expect(screen.getByRole("region", { name: "Conversation" })).not.toHaveTextContent("Project status");
  expect((await client.askConversations({ projectId: null, cursor: null })).items).toHaveLength(1);
});
it("loads pages and retries list failures", async () => {
  const client = setup();
  for (let i = 0; i < 20; i++)
    await client.startAsk({
      key: `key-${i}`,
      projectId: null,
      screen: "manager",
      kind: "chat",
      text: `Question ${i}`,
      language: "en",
      again: false,
    });
  const original = client.askConversations;
  const list = vi
    .spyOn(client, "askConversations")
    .mockRejectedValueOnce(new Error())
    .mockImplementation(original);
  fireEvent.click(screen.getByRole("button", { name: "History" }));
  fireEvent.click(await screen.findByRole("button", { name: "Try again" }));
  expect(await screen.findAllByRole("listitem")).toHaveLength(20);
  fireEvent.click(screen.getByRole("button", { name: "Show more" }));
  await waitFor(() => expect(screen.getAllByRole("listitem")).toHaveLength(22));
  expect(list).toHaveBeenCalledWith({ projectId: null, cursor: "20" });
});

it("filters by project and shows the empty state", async () => {
  const client = setup();
  await client.startAsk({
    key: "project-key",
    projectId: "fixture-workspace",
    screen: "manager",
    kind: "chat",
    text: "Scoped chat",
    language: "en",
    again: false,
  });
  fireEvent.click(screen.getByRole("button", { name: "History" }));
  expect(await screen.findByText("Scoped chat")).toBeInTheDocument();
  fireEvent.change(screen.getByLabelText("Project"), { target: { value: "fixture-workspace" } });
  expect(await screen.findByText("Scoped chat")).toBeInTheDocument();
  expect(screen.queryByText("Project status")).not.toBeInTheDocument();
  fireEvent.change(screen.getByLabelText("Project"), { target: { value: "fixture-sandbox" } });
  expect(await screen.findByText("No data")).toBeInTheDocument();
});
it("shows loading and retries an uncertain deletion with the same key", async () => {
  const client = setup();
  const originalList = client.askConversations;
  let release!: () => void;
  vi.spyOn(client, "askConversations").mockImplementationOnce(async (input) => {
    await new Promise<void>((resolve) => {
      release = resolve;
    });
    return originalList(input);
  });
  const originalDelete = client.deleteAsk;
  const remove = vi
    .spyOn(client, "deleteAsk")
    .mockResolvedValueOnce({ kind: "result_unknown" })
    .mockImplementation(originalDelete);
  fireEvent.click(screen.getByRole("button", { name: "History" }));
  expect(await screen.findByRole("status")).toHaveTextContent("Loading");
  release();
  const row = (await screen.findByText("Project status")).closest("li")!;
  fireEvent.click(within(row).getByRole("button", { name: "Delete: Project status" }));
  fireEvent.click(within(row).getByRole("button", { name: "Delete" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("Could not delete");
  fireEvent.click(within(row).getByRole("button", { name: "Delete" }));
  await waitFor(() => expect(screen.queryByText("Project status")).not.toBeInTheDocument());
  expect(remove.mock.calls[0][0]).toEqual(remove.mock.calls[1][0]);
});
