import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { LocaleProvider } from "@/lib/i18n/provider";
import type { BootstrapTokenStatus, StudioClient } from "@/lib/studio-client";
import { StudioProvider } from "@/lib/studio-provider";
import { WritableScope } from "@/components/async-state";
import { createHarness } from "@/lib/fixture/test-harness";
import { BootstrapTokenPanel } from "./bootstrap-token-panel";

const stored = {
  stored: true,
  storedAt: "2026-12-31T08:00:00Z",
  checkedAt: "2026-12-31T08:01:00Z",
  lastUsedAt: "2026-12-31T08:02:00Z",
  result: "checked",
  permissions: ["repo", "contents:write"],
  revision: 4,
  etag: '"bootstrap-token-4"',
  draftId: null,
  state: null,
  draftResult: null,
};

function show(
  status: BootstrapTokenStatus = stored,
  locale: "en" | "vi" = "en",
  overrides: Record<string, unknown> = {},
) {
  const { client } = createHarness();
  Object.assign(client, {
    bootstrapTokenStatus: vi.fn().mockResolvedValue(status),
    saveBootstrapToken: vi.fn().mockResolvedValue(undefined),
    removeBootstrapToken: vi.fn().mockResolvedValue(undefined),
    ...overrides,
  });
  render(
    <LocaleProvider>
      <StudioProvider client={client}>
        <WritableScope writable>
          <BootstrapTokenPanel client={client} locale={locale} />
        </WritableScope>
      </StudioProvider>
    </LocaleProvider>,
  );
  return client as StudioClient;
}

it("shows stored token details separately from a refused replacement draft", async () => {
  show({ ...stored, draftId: "opaque-draft", state: "failed", draftResult: "missing_contents" });
  expect(await screen.findByText("Token stored and still in use")).toBeInTheDocument();
  expect(screen.getByText(/Last used:/)).toHaveTextContent("Last used:");
  expect(screen.getByText(/Permissions: repo, contents:write/)).toBeInTheDocument();
  expect(screen.getByRole("alert")).toHaveTextContent(
    "The new token is missing Contents permission. The new token was refused. The stored token remains in use.",
  );
  expect(document.body).not.toHaveTextContent("opaque-draft");
});

it("explains that empty permission metadata is unavailable for a fine-grained token", async () => {
  show({ ...stored, result: "checked:", permissions: [] }, "vi");
  expect(await screen.findByText(/GitHub không cung cấp danh sách quyền/)).toBeInTheDocument();
});

it("clears the password on submit and on leaving the block", async () => {
  const client = show();
  const input = await screen.findByLabelText("GitHub token");
  expect(input).toHaveAttribute("type", "password");
  expect(input).toHaveAttribute("autocomplete", "off");
  fireEvent.change(input, { target: { value: "secret-token" } });
  fireEvent.click(screen.getByRole("button", { name: "Replace token" }));
  await waitFor(() => expect(input).toHaveValue(""));
  expect(client.saveBootstrapToken).toHaveBeenCalledWith(
    expect.objectContaining({ token: "secret-token", revision: 4 }),
    expect.any(String),
    '"bootstrap-token-4"',
  );
});

it("names bootstrap as the dependency that prevents removal", async () => {
  show(stored, "en", {
    removeBootstrapToken: vi.fn().mockRejectedValue(new Error("bootstrap_enabled")),
  });
  await screen.findByText("Token stored");
  fireEvent.click(screen.getByRole("button", { name: "Remove token" }));
  fireEvent.click(screen.getByRole("button", { name: "Confirm removal" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("Turn off repository creation first");
});

it("confirms a completed token removal", async () => {
  let reads = 0;
  const removed = {
    ...stored,
    stored: false,
    storedAt: null,
    checkedAt: null,
    lastUsedAt: null,
    result: "removed",
    permissions: [],
    revision: 5,
    etag: '"bootstrap-token-5"',
    draftId: "opaque-draft",
    state: "saved",
    draftResult: "removed",
  };
  const client = show(stored, "en", {
    bootstrapTokenStatus: vi.fn().mockImplementation(() => Promise.resolve(reads++ ? removed : stored)),
  });
  fireEvent.click(await screen.findByRole("button", { name: "Remove token" }));
  fireEvent.click(screen.getByRole("button", { name: "Confirm removal" }));
  expect(await screen.findByText("Token removed.")).toBeInTheDocument();
  expect(client.removeBootstrapToken).toHaveBeenCalledWith(4, expect.any(String), stored.etag);
  expect(screen.queryByText("opaque-draft")).not.toBeInTheDocument();
});

it("says a new token is being checked while it is saved, not that it is removed", async () => {
  show({ ...stored, draftId: "d", state: "saving", draftResult: "checked" });
  expect(await screen.findByText("Checking the new token…")).toBeInTheDocument();
  expect(screen.queryByText("Removing the token…")).not.toBeInTheDocument();
});

it("shows a token saved while GitHub is simulated as saved", async () => {
  show({ ...stored, draftId: "d", state: "saved", draftResult: "simulated" });
  expect(await screen.findByText("New token saved.")).toBeInTheDocument();
  expect(screen.queryByRole("alert")).not.toBeInTheDocument();
});

it("asks for the token again when the draft expired without a result", async () => {
  show({ ...stored, draftId: "d", state: "expired", draftResult: null });
  expect(await screen.findByRole("alert")).toHaveTextContent("The draft expired.");
});
