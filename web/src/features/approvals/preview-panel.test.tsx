import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, it, vi } from "vitest";
import { StudioProvider } from "@/lib/studio-provider";
import { LocaleProvider } from "@/lib/i18n/provider";
import { createHarness } from "@/lib/fixture/test-harness";
import { PreviewPanel } from "./preview-panel";

it("opens one preview on double click and progresses by reads", async () => {
  const h = createHarness();
  const snapshot = await h.client.snapshot(h.projectId);
  const gate = snapshot.gates.find((g) => g.gate === "design" && g.state === "pending")!;
  const open = vi.spyOn(h.client, "openPreview");
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <PreviewPanel projectId={h.projectId} requestId={gate.requestId} available />
      </StudioProvider>
    </LocaleProvider>,
  );
  const user = userEvent.setup();
  await user.dblClick(await screen.findByRole("button", { name: "Open preview" }));
  expect(await screen.findByText("Preview requested.")).toBeVisible();
  expect(open).toHaveBeenCalledTimes(1);
});

it("explains a ready preview after reload and its static mode", async () => {
  const h = createHarness();
  const snapshot = await h.client.snapshot(h.projectId);
  const gate = snapshot.gates.find((g) => g.gate === "design" && g.state === "pending")!;
  vi.spyOn(h.client, "currentPreview").mockResolvedValue({
    id: "1234567890abcdef",
    status: "ready",
    reason: null,
    expiresAt: "2027-01-01T00:00:00Z",
    mode: "static_html",
    etag: '"v1"',
  });
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <PreviewPanel projectId={h.projectId} requestId={gate.requestId} available />
      </StudioProvider>
    </LocaleProvider>,
  );
  expect(await screen.findByText("The opening link is no longer available after reloading.")).toBeVisible();
  expect(screen.getByText("This is an idea; the page will be built again as code.")).toBeVisible();
  expect(screen.getByRole("button", { name: "Close and open again" })).toBeVisible();
  expect(screen.queryByRole("link", { name: "Open the app" })).toBeNull();
});

it("refuses a foreign preview origin", async () => {
  const h = createHarness();
  const snapshot = await h.client.snapshot(h.projectId);
  const gate = snapshot.gates.find((g) => g.gate === "design" && g.state === "pending")!;
  const ready = {
    id: "1234567890abcdef",
    status: "ready" as const,
    reason: null,
    expiresAt: "2027-01-01T00:00:00Z",
    mode: "route" as const,
    etag: '"v1"',
  };
  vi.spyOn(h.client, "currentPreview")
    .mockResolvedValueOnce({ ...ready, id: null, status: null })
    .mockResolvedValue(ready);
  vi.spyOn(h.client, "openPreview").mockResolvedValue({
    kind: "recorded",
    value: { id: ready.id, origin: "https://example.invalid", token: "once", expiresAt: ready.expiresAt },
  });
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <PreviewPanel projectId={h.projectId} requestId={gate.requestId} available />
      </StudioProvider>
    </LocaleProvider>,
  );
  await userEvent.setup().click(await screen.findByRole("button", { name: "Open preview" }));
  expect(await screen.findByText("Preview is not available.")).toBeVisible();
  expect(screen.queryByRole("link", { name: "Open the app" })).toBeNull();
});

it.each(["left", "middle"] as const)(
  "removes the one-use token after opening (%s button)",
  async (button) => {
    const h = createHarness();
    const snapshot = await h.client.snapshot(h.projectId);
    const gate = snapshot.gates.find((g) => g.gate === "design" && g.state === "pending")!;
    const ready = {
      id: "1234567890abcdef",
      status: "ready" as const,
      reason: null,
      expiresAt: "2027-01-01T00:00:00Z",
      mode: "route" as const,
      etag: '"v1"',
    };
    vi.spyOn(h.client, "currentPreview")
      .mockResolvedValueOnce({ ...ready, id: null, status: null })
      .mockResolvedValue(ready);
    vi.spyOn(h.client, "openPreview").mockResolvedValue({
      kind: "recorded",
      value: {
        id: ready.id,
        origin: `https://pv-${ready.id}.localhost:8444`,
        token: "once",
        expiresAt: ready.expiresAt,
      },
    });
    render(
      <LocaleProvider>
        <StudioProvider client={h.client}>
          <PreviewPanel projectId={h.projectId} requestId={gate.requestId} available />
        </StudioProvider>
      </LocaleProvider>,
    );
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "Open preview" }));
    const link = await screen.findByRole("link", { name: "Open the app" });
    expect(link).toHaveAttribute("href", expect.stringContaining("token=once"));
    link.addEventListener("click", (event) => event.preventDefault());
    // Trình duyệt mở href ngay sau sự kiện, nên lúc đó token phải còn.
    fireEvent(
      link,
      new MouseEvent(button === "left" ? "click" : "auxclick", {
        bubbles: true,
        cancelable: true,
        button: button === "left" ? 0 : 1,
      }),
    );
    expect(link).toHaveAttribute("href", expect.stringContaining("token=once"));
    await waitFor(() => expect(link).toHaveAttribute("href", `https://pv-${ready.id}.localhost:8444/`));
    expect(document.documentElement.innerHTML).not.toContain("token=once");
  },
);

it("does not poll while hidden or after unmount", async () => {
  const h = createHarness();
  const snapshot = await h.client.snapshot(h.projectId);
  const gate = snapshot.gates.find((g) => g.gate === "design" && g.state === "pending")!;
  const read = vi.spyOn(h.client, "currentPreview").mockResolvedValue({
    id: "1234567890abcdef",
    status: "requested",
    reason: null,
    expiresAt: null,
    mode: "route",
    etag: '"v1"',
  });
  const rendered = render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <PreviewPanel projectId={h.projectId} requestId={gate.requestId} available />
      </StudioProvider>
    </LocaleProvider>,
  );
  await screen.findByText("Preview requested.");
  vi.useFakeTimers();
  Object.defineProperty(document, "hidden", { configurable: true, value: true });
  const count = read.mock.calls.length;
  await act(async () => {
    await vi.advanceTimersByTimeAsync(6000);
  });
  expect(read).toHaveBeenCalledTimes(count);
  rendered.unmount();
  Object.defineProperty(document, "hidden", { configurable: true, value: false });
  await act(async () => {
    await vi.advanceTimersByTimeAsync(6000);
  });
  expect(read).toHaveBeenCalledTimes(count);
  vi.useRealTimers();
});

it("closes a tokenless preview before opening a new intent", async () => {
  const h = createHarness();
  const snapshot = await h.client.snapshot(h.projectId);
  const gate = snapshot.gates.find((g) => g.gate === "design" && g.state === "pending")!;
  const view = {
    id: "1234567890abcdef",
    status: "ready" as const,
    reason: null,
    expiresAt: "2027-01-01T00:00:00Z",
    mode: "route" as const,
    etag: '"v1"',
  };
  vi.spyOn(h.client, "currentPreview")
    .mockResolvedValueOnce(view)
    .mockResolvedValueOnce({ ...view, status: "closed" })
    .mockResolvedValue({ ...view, status: "requested" });
  const close = vi.spyOn(h.client, "closePreview").mockResolvedValue({ kind: "recorded", value: {} });
  const open = vi.spyOn(h.client, "openPreview").mockResolvedValue({
    kind: "recorded",
    value: {
      id: view.id,
      origin: `https://pv-${view.id}.localhost:8444`,
      token: "once",
      expiresAt: view.expiresAt,
    },
  });
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <PreviewPanel projectId={h.projectId} requestId={gate.requestId} available />
      </StudioProvider>
    </LocaleProvider>,
  );
  await userEvent.setup().click(await screen.findByRole("button", { name: "Close and open again" }));
  expect(await screen.findByText("Preview requested.", {}, { timeout: 5000 })).toBeVisible();
  expect(close).toHaveBeenCalledTimes(1);
  expect(open).toHaveBeenCalledTimes(1);
  expect(close.mock.calls[0][0].idempotencyKey).not.toBe(open.mock.calls[0][0].idempotencyKey);
});

it.each([
  ["closed", "Preview is closed."],
  ["failed", "Preview failed."],
] as const)("offers reopening after %s", async (status, message) => {
  const h = createHarness();
  const snapshot = await h.client.snapshot(h.projectId);
  const gate = snapshot.gates.find((g) => g.gate === "design" && g.state === "pending")!;
  vi.spyOn(h.client, "currentPreview").mockResolvedValue({
    id: "1234567890abcdef",
    status,
    reason: "owner_closed",
    expiresAt: null,
    mode: "route",
    etag: '"v1"',
  });
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <PreviewPanel projectId={h.projectId} requestId={gate.requestId} available />
      </StudioProvider>
    </LocaleProvider>,
  );
  expect(await screen.findByText(message)).toBeVisible();
  expect(screen.getByText("Closed by the owner.")).toBeVisible();
  expect(screen.getByRole("button", { name: "Open again" })).toBeVisible();
});

it.each(["pending", "blocked", "unknown"] as const)("shows %s command feedback", async (kind) => {
  const h = createHarness();
  const snapshot = await h.client.snapshot(h.projectId);
  const gate = snapshot.gates.find((g) => g.gate === "design" && g.state === "pending")!;
  const open = vi.spyOn(h.client, "openPreview");
  if (kind === "pending") open.mockResolvedValue({ kind: "pending", statusUrl: "/status" });
  else if (kind === "blocked")
    open.mockResolvedValue({
      kind: "blocked",
      reasons: ["preview_limit"],
    });
  else open.mockRejectedValue(new Error("response_lost"));
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <PreviewPanel projectId={h.projectId} requestId={gate.requestId} available />
      </StudioProvider>
    </LocaleProvider>,
  );
  await userEvent.setup().click(await screen.findByRole("button", { name: "Open preview" }));
  const message =
    kind === "pending"
      ? /Decision pending/
      : kind === "blocked"
        ? /The preview limit has been reached/
        : /Result unknown/;
  expect(await screen.findByText(message)).toBeVisible();
});

it.each([
  ["building", null, "Preview is building."],
  [null, "preview_disabled", "Preview is disabled on this installation."],
] as const)("shows the %s preview state", async (status, reason, message) => {
  const h = createHarness();
  const snapshot = await h.client.snapshot(h.projectId);
  const gate = snapshot.gates.find((g) => g.gate === "design" && g.state === "pending")!;
  vi.spyOn(h.client, "currentPreview").mockResolvedValue({
    id: null,
    status,
    reason,
    expiresAt: null,
    mode: null,
    etag: null,
  });
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <PreviewPanel projectId={h.projectId} requestId={gate.requestId} available />
      </StudioProvider>
    </LocaleProvider>,
  );
  expect(await screen.findByText(message)).toBeVisible();
  expect(screen.queryByRole("button", { name: "Open preview" })).toBeNull();
});

it("shows unavailable when the gate no longer permits preview", async () => {
  const h = createHarness();
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <PreviewPanel projectId={h.projectId} requestId="irrelevant" available={false} />
      </StudioProvider>
    </LocaleProvider>,
  );
  expect(screen.getByText("Preview is not available.")).toBeVisible();
  expect(screen.queryByRole("button", { name: "Open preview" })).toBeNull();
});
