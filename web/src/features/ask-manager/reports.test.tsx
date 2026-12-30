import { fireEvent, render, screen, waitFor } from "@testing-library/react";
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
  fireEvent.click(screen.getByRole("button", { name: "Reports" }));
  return client;
}
it("disables request reports without a project and opens daily report in chat", async () => {
  const client = setup();
  const report = vi.spyOn(client, "createReport");
  expect(screen.getByLabelText("One request")).toBeDisabled();
  expect(screen.getByText("Choose a project first")).toBeInTheDocument();
  await waitFor(() => expect(screen.getByRole("button", { name: "Daily report" })).toBeEnabled());
  fireEvent.click(screen.getByRole("button", { name: "Daily report" }));
  await waitFor(() =>
    expect(report).toHaveBeenCalledWith(expect.objectContaining({ kind: "day", projectId: null })),
  );
  expect(screen.getByRole("region", { name: "Conversation" })).toBeInTheDocument();
});
it("saves the schedule with revision and keeps the switch unchanged until the response", async () => {
  const client = setup();
  let resolve!: () => void;
  const original = client.saveAskSchedule;
  const save = vi.spyOn(client, "saveAskSchedule").mockImplementation(async (input) => {
    await new Promise<void>((r) => {
      resolve = r;
    });
    return original(input);
  });
  const toggle = await screen.findByRole("switch", { name: "Create a daily report every morning" });
  fireEvent.click(toggle);
  expect(toggle).toHaveAttribute("aria-checked", "false");
  expect(save).toHaveBeenCalledWith(expect.objectContaining({ enabled: true, revision: 0, etag: null }));
  resolve();
  await waitFor(() => expect(toggle).toHaveAttribute("aria-checked", "true"));
});
it("retries an uncertain save with the same key", async () => {
  const client = setup();
  const original = client.saveAskSchedule;
  const save = vi
    .spyOn(client, "saveAskSchedule")
    .mockImplementationOnce(async () => ({ kind: "result_unknown" }))
    .mockImplementation(original);
  fireEvent.click(await screen.findByRole("switch", { name: "Create a daily report every morning" }));
  fireEvent.click(await screen.findByRole("button", { name: "Try again" }));
  await waitFor(() => expect(save).toHaveBeenCalledTimes(2));
  expect(save.mock.calls[1][0]).toEqual(save.mock.calls[0][0]);
  await waitFor(() => expect(screen.getByRole("switch")).toHaveAttribute("aria-checked", "true"));
});
it("reloads a stale schedule and tells the owner", async () => {
  const client = setup();
  const load = vi.spyOn(client, "askSchedule");
  vi.spyOn(client, "saveAskSchedule").mockResolvedValueOnce({ kind: "stale", currentRevision: 1 });
  fireEvent.click(await screen.findByRole("switch", { name: "Create a daily report every morning" }));
  expect(await screen.findByText("Changed elsewhere")).toBeInTheDocument();
  expect(load).toHaveBeenCalledTimes(2);
});
it("loads project requests newest first and creates the selected request report", async () => {
  const client = setup();
  const report = vi.spyOn(client, "createReport");
  await screen.findByRole("option", { name: "Notes" });
  fireEvent.change(screen.getByLabelText("Project"), { target: { value: "fixture-workspace" } });
  const snapshot = await client.snapshot("fixture-workspace");
  const sorted = [...snapshot.requests].sort((a, b) => b.createdAt.localeCompare(a.createdAt));
  expect(sorted.length).toBeGreaterThan(0);
  await waitFor(() => expect(screen.getByLabelText("One request")).toBeEnabled());
  const options = Array.from((screen.getByLabelText("One request") as HTMLSelectElement).options);
  expect(options.map((o) => o.value)).toEqual(sorted.map((r) => r.data.key));
  fireEvent.click(screen.getByRole("button", { name: "Create request report" }));
  await waitFor(() =>
    expect(report).toHaveBeenCalledWith(
      expect.objectContaining({
        kind: "request",
        projectId: "fixture-workspace",
        requestKey: sorted[0].data.key,
      }),
    ),
  );
});
it("retries a failed request list", async () => {
  const client = setup();
  await screen.findByRole("option", { name: "Notes" });
  const original = client.snapshot;
  // Hỏng tới khi bấm thử lại: lượt đọc nền chen vào giữa không được làm mất lỗi.
  let broken = true;
  vi.spyOn(client, "snapshot").mockImplementation(async (projectId) => {
    if (projectId === "fixture-workspace" && broken) throw new Error();
    return original(projectId);
  });
  fireEvent.change(screen.getByLabelText("Project"), { target: { value: "fixture-workspace" } });
  const again = await screen.findByRole("button", { name: "Try again" });
  broken = false;
  fireEvent.click(again);
  await waitFor(() => expect(screen.getByLabelText("One request")).toBeEnabled());
});
it("saves the chosen time and shows the stored timezone", async () => {
  const client = setup();
  const save = vi.spyOn(client, "saveAskSchedule");
  const input = await screen.findByLabelText("Time");
  fireEvent.change(input, { target: { value: "09:30" } });
  fireEvent.click(screen.getByRole("button", { name: "Save time" }));
  await waitFor(() =>
    expect(save).toHaveBeenCalledWith(expect.objectContaining({ minuteOfDay: 570, revision: 0 })),
  );
  await waitFor(() => expect(screen.getByRole("button", { name: "Save time" })).toBeDisabled());
  fireEvent.click(screen.getByRole("switch"));
  expect(await screen.findByText(/Runs at 09:30 \(Asia\/Ho_Chi_Minh\)/)).toBeInTheDocument();
});

it("says when the first report comes if the time of today has passed", async () => {
  const client = setup();
  const save = vi.spyOn(client, "saveAskSchedule");
  const input = await screen.findByLabelText("Time");
  fireEvent.change(input, { target: { value: "00:00" } });
  fireEvent.click(screen.getByRole("button", { name: "Save time" }));
  await waitFor(() => expect(save).toHaveBeenCalledTimes(1));
  await waitFor(() => expect(screen.getByRole("switch")).toBeEnabled());
  expect(screen.queryByText(/first report comes tomorrow/)).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole("switch"));
  expect(await screen.findByText(/first report comes tomorrow at 00:00/)).toBeInTheDocument();
});
it("creates the weekly report", async () => {
  const client = setup();
  const report = vi.spyOn(client, "createReport");
  await waitFor(() => expect(screen.getByRole("button", { name: "Weekly report" })).toBeEnabled());
  fireEvent.click(screen.getByRole("button", { name: "Weekly report" }));
  await waitFor(() => expect(report).toHaveBeenCalledWith(expect.objectContaining({ kind: "week" })));
});
