import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { it, expect } from "vitest";
import { LocaleProvider } from "@/lib/i18n/provider";
import { StudioProvider } from "@/lib/studio-provider";
import { createHarness } from "@/lib/fixture/test-harness";
import { Runtime } from "./runtime";

async function manage(label: string) {
  fireEvent.click(await screen.findByRole("button", { name: `Edit, turn off or remove ${label}` }));
}

it("shows the managed account groups before running activity", async () => {
  localStorage.setItem("aegisflow.locale", "en");
  const h = createHarness();
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <Runtime />
      </StudioProvider>
    </LocaleProvider>,
  );
  expect(
    await screen.findByRole("heading", { name: "Switch account when quota runs out" }),
  ).toBeInTheDocument();
  expect(screen.getByRole("heading", { name: "Running now" })).toBeInTheDocument();
  localStorage.clear();
});

it("sends the full order with revisions and reloads after a stale response", async () => {
  const { fireEvent, waitFor } = await import("@testing-library/react");
  const { vi } = await import("vitest");
  const h = createHarness();
  const view = await h.client.accounts();
  const group = view.clis.find((g) => g.cli === "claude")!;
  const order = vi.spyOn(h.client, "orderAccounts").mockResolvedValue({ kind: "stale" });
  const reads = vi.spyOn(h.client, "accounts");
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <Runtime />
      </StudioProvider>
    </LocaleProvider>,
  );
  await manage(group.accounts[1].label);
  fireEvent.click(screen.getByRole("button", { name: `Use first ${group.accounts[1].label}` }));
  await waitFor(() =>
    expect(order).toHaveBeenCalledWith(
      {
        cli: "claude",
        order: [group.accounts[1], group.accounts[0]].map(({ id, revision }) => ({ id, revision })),
      },
      expect.any(String),
    ),
  );
  expect(await screen.findByText("The data changed. Reloaded the latest data.")).toBeInTheDocument();
  await waitFor(() => expect(reads.mock.calls.length).toBeGreaterThan(1));
});

it("disables removal while busy and confirms removal for an idle account", async () => {
  const { fireEvent, waitFor } = await import("@testing-library/react");
  const { vi } = await import("vitest");
  const h = createHarness();
  const view = await h.client.accounts();
  const account = view.clis[0].accounts[0];
  const remove = vi.spyOn(h.client, "removeAccount");
  h.client.accounts = async () => ({
    ...view,
    clis: view.clis.map((g) => ({
      ...g,
      accounts: g.accounts.map((a) => (a.id === account.id ? { ...a, busy: true } : a)),
    })),
  });
  const ui = render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <Runtime />
      </StudioProvider>
    </LocaleProvider>,
  );
  await manage(account.label);
  expect(screen.getByRole("button", { name: `Remove ${account.label}` })).toBeDisabled();
  ui.unmount();
  h.client.accounts = async () => view;
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <Runtime />
      </StudioProvider>
    </LocaleProvider>,
  );
  await manage(account.label);
  fireEvent.click(screen.getByRole("button", { name: `Remove ${account.label}` }));
  fireEvent.click(screen.getByRole("button", { name: `Remove account ${account.label}` }));
  await waitFor(() =>
    expect(remove).toHaveBeenCalledWith(
      { id: account.id, revision: account.revision, etag: account.etag },
      expect.any(String),
    ),
  );
});

it.each(["ok", "key"] as const)("announces a %s check result", async (result) => {
  const { fireEvent, waitFor } = await import("@testing-library/react");
  const { vi } = await import("vitest");
  const h = createHarness();
  const account = (await h.client.accounts()).clis[0].accounts[0];
  const original = h.client.createAccountDraft.bind(h.client);
  const create = vi.spyOn(h.client, "createAccountDraft").mockImplementation(async (body, key) => {
    const draft = await original(body, key);
    return draft.kind === "recorded"
      ? { kind: "recorded", value: { ...draft.value, state: "checked", resultCode: result } }
      : draft;
  });
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <Runtime />
      </StudioProvider>
    </LocaleProvider>,
  );
  fireEvent.click(await screen.findByRole("button", { name: `Check ${account.label}` }));
  await waitFor(() =>
    expect(create).toHaveBeenCalledWith(
      expect.objectContaining({ accountId: account.id, purpose: "check" }),
      expect.any(String),
    ),
  );
  expect(
    await screen.findByText(result === "ok" ? "Check succeeded." : /Check failed.*provider rejected the key/),
  ).toBeInTheDocument();
});

it("turns an enabled account off with its revision", async () => {
  const { fireEvent, waitFor } = await import("@testing-library/react");
  const { vi } = await import("vitest");
  const h = createHarness();
  const account = (await h.client.accounts()).clis[0].accounts[0];
  const toggle = vi.spyOn(h.client, "setAccountEnabled");
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <Runtime />
      </StudioProvider>
    </LocaleProvider>,
  );
  await manage(account.label);
  fireEvent.click(screen.getByRole("button", { name: `Turn off ${account.label}` }));
  await waitFor(() =>
    expect(toggle).toHaveBeenCalledWith(
      { id: account.id, revision: account.revision, etag: account.etag, enabled: false },
      expect.any(String),
    ),
  );
});

it("explains a refused account command with its code", async () => {
  const { fireEvent } = await import("@testing-library/react");
  const { vi } = await import("vitest");
  const h = createHarness();
  const account = (await h.client.accounts()).clis[0].accounts[0];
  vi.spyOn(h.client, "setAccountEnabled").mockResolvedValue({ kind: "refused", code: "check_invalid" });
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <Runtime />
      </StudioProvider>
    </LocaleProvider>,
  );
  await manage(account.label);
  fireEvent.click(screen.getByRole("button", { name: `Turn off ${account.label}` }));
  expect(await screen.findByText("Check again before saving.")).toBeInTheDocument();
});

it.each(["setup_token", "claude_login", "chatgpt", "api_key"] as const)(
  "reconnects %s with the correct dialog",
  async (kind) => {
    const { fireEvent } = await import("@testing-library/react");
    const h = createHarness();
    const view = await h.client.accounts();
    const target = view.clis[0].accounts[0];
    h.client.accounts = async () => ({
      ...view,
      clis: view.clis.map((g) => ({
        ...g,
        accounts: g.accounts.map((a) =>
          a.id === target.id ? { ...a, kind, state: "needs_signin" as const } : a,
        ),
      })),
    });
    render(
      <LocaleProvider>
        <StudioProvider client={h.client}>
          <Runtime />
        </StudioProvider>
      </LocaleProvider>,
    );
    fireEvent.click(
      await screen.findByRole("button", {
        name: `${kind === "api_key" ? "Replace key" : "Sign in again"} ${target.label}`,
      }),
    );
    expect(await screen.findByRole("dialog")).toBeInTheDocument();
    if (kind === "api_key")
      expect(screen.getByRole("heading", { name: `Replace key: ${target.label}` })).toBeInTheDocument();
    else expect(screen.getByRole("heading", { name: `Sign in again: ${target.label}` })).toBeInTheDocument();
    if (kind === "setup_token") {
      expect(screen.getByRole("radio", { name: /Browser on this machine/ })).toBeChecked();
      expect(screen.queryByRole("radio", { name: /Device code/ })).not.toBeInTheDocument();
    }
  },
);

it("retries a failed check read", async () => {
  const { fireEvent, waitFor } = await import("@testing-library/react");
  const { vi } = await import("vitest");
  const h = createHarness();
  const account = (await h.client.accounts()).clis[0].accounts[0];
  const original = h.client.createAccountDraft.bind(h.client);
  let draft: Awaited<ReturnType<typeof h.client.accountDraft>>;
  vi.spyOn(h.client, "createAccountDraft").mockImplementation(async (body, key) => {
    const result = await original(body, key);
    if (result.kind !== "recorded") return result;
    draft = { ...result.value, state: "checking" };
    return { kind: "recorded", value: draft };
  });
  const read = vi
    .spyOn(h.client, "accountDraft")
    .mockRejectedValueOnce(Error())
    .mockImplementation(async () => ({ ...draft, state: "checked", resultCode: "ok" }));
  const ui = render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <Runtime />
      </StudioProvider>
    </LocaleProvider>,
  );
  fireEvent.click(await screen.findByRole("button", { name: `Check ${account.label}` }));
  await waitFor(() => expect(read).toHaveBeenCalledTimes(2), { timeout: 6000 });
  expect(await screen.findByText("Check succeeded.")).toBeInTheDocument();
  ui.unmount();
}, 9000);

it("stops check polling on unmount", async () => {
  const { fireEvent } = await import("@testing-library/react");
  const { vi } = await import("vitest");
  const h = createHarness();
  const account = (await h.client.accounts()).clis[0].accounts[0];
  const original = h.client.createAccountDraft.bind(h.client);
  vi.spyOn(h.client, "createAccountDraft").mockImplementation(async (body, key) => {
    const result = await original(body, key);
    return result.kind === "recorded"
      ? { kind: "recorded", value: { ...result.value, state: "checking" } }
      : result;
  });
  const read = vi.spyOn(h.client, "accountDraft");
  const ui = render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <Runtime />
      </StudioProvider>
    </LocaleProvider>,
  );
  fireEvent.click(await screen.findByRole("button", { name: `Check ${account.label}` }));
  await new Promise((resolve) => setTimeout(resolve, 100));
  ui.unmount();
  await new Promise((resolve) => setTimeout(resolve, 2100));
  expect(read).not.toHaveBeenCalled();
}, 5000);

it("shows which models are allowed, folded by default", async () => {
  const { within } = await import("@testing-library/react");
  const h = createHarness();
  const view = await h.client.accounts();
  const target = view.clis[0].accounts[0];
  const model = { allowed: false, reasonCode: null, source: "check", checkedAt: null };
  h.client.accounts = async () => ({
    ...view,
    clis: view.clis.map((g) => ({
      ...g,
      accounts: g.accounts.map((a) =>
        a.id === target.id
          ? {
              ...a,
              state: "quota" as const,
              models: [
                { ...model, model: "sample", status: "available", allowed: true },
                { ...model, model: "claude-opus-x", status: "not_checked", source: "provider_list" },
                { ...model, model: "refused", status: "not_allowed", reasonCode: "model_missing" },
              ],
            }
          : a,
      ),
    })),
  });
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <Runtime />
      </StudioProvider>
    </LocaleProvider>,
  );
  const card = within((await screen.findByRole("button", { name: `Check ${target.label}` })).closest("li")!);
  expect(card.getByText(/Out of quota/).className).toContain("bg-warning-surface");
  expect(card.getByText("1 allowed of 3")).toBeInTheDocument();
  expect(card.getByText("sample")).toBeInTheDocument();
  expect(card.queryByText("refused")).toBeNull();
  const modelsButton = card.getByRole("button", { name: `Models 1 allowed of 3 ${target.label}` });
  expect(modelsButton).toHaveAccessibleName(`Models 1 allowed of 3 ${target.label}`);
  expect(modelsButton.textContent).toBe(`Models 1 allowed of 3 ${target.label}`);
  fireEvent.click(modelsButton);
  expect(card.getByRole("switch", { name: `Allow sample · ${target.label}` })).toBeChecked();
  expect(card.getByRole("switch", { name: `Allow refused · ${target.label}` })).not.toBeChecked();
  expect(card.getByText("The selected model is not available for this key.")).toBeInTheDocument();
  expect(card.getByText(/strong, costs more/).closest("li")).toHaveTextContent("claude-opus-x");
});

it("turns a model off at once and tests an unchecked one before turning it on", async () => {
  const { vi } = await import("vitest");
  const h = createHarness();
  const account = (await h.client.accounts()).clis[0].accounts[0];
  const allow = vi.spyOn(h.client, "allowModel");
  const read = vi.spyOn(h.client, "accountDraft");
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <Runtime />
      </StudioProvider>
    </LocaleProvider>,
  );
  fireEvent.click(await screen.findByRole("button", { name: new RegExp(`^Models .*${account.label}$`) }));
  const name = `Allow sample-cheap · ${account.label}`;
  fireEvent.click(screen.getByRole("switch", { name }));
  expect(await screen.findByText(/sample-cheap is off/)).toBeInTheDocument();
  await waitFor(() => expect(screen.getByRole("switch", { name })).not.toBeChecked());
  expect(allow).toHaveBeenCalledWith(
    { id: account.id, revision: account.revision, etag: account.etag, model: "sample-cheap", allowed: false },
    expect.any(String),
  );
  expect(read).not.toHaveBeenCalled();
  for (const [model, text] of [
    ["sample-new", "sample-new works and is on."],
    ["sample-not-allowed", /sample-not-allowed was not turned on\. The selected model is not available/],
  ] as const) {
    const add = await screen.findByRole("button", { name: `Add a model by name ${account.label}` });
    await waitFor(() => expect(add).toBeEnabled());
    fireEvent.click(add);
    fireEvent.change(screen.getByRole("combobox", { name: "Model name" }), {
      target: { value: ` ${model} ` },
    });
    fireEvent.click(screen.getByRole("button", { name: "Test and add" }));
    expect(await screen.findByText(text)).toBeInTheDocument();
  }
  expect(read).toHaveBeenCalledTimes(2);
  expect(screen.getByRole("switch", { name: `Allow sample-new · ${account.label}` })).toBeChecked();
});

it("offers a name instead of a list for a Claude sign-in", async () => {
  const h = createHarness();
  const view = await h.client.accounts();
  const target = view.clis[0].accounts[0];
  h.client.accounts = async () => ({
    ...view,
    clis: view.clis.map((g) => ({
      ...g,
      accounts: g.accounts.map((a) => (a.id === target.id ? { ...a, kind: "claude_login" as const } : a)),
    })),
  });
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <Runtime />
      </StudioProvider>
    </LocaleProvider>,
  );
  expect(
    await screen.findByRole("button", { name: `Add a model by name ${target.label}` }),
  ).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: `Get list ${target.label}` })).toBeNull();
});

it("keeps showing a running model job and reads again until it ends", async () => {
  const { vi } = await import("vitest");
  const h = createHarness();
  const view = await h.client.accounts();
  const target = view.clis[0].accounts[0];
  let running = true;
  const reads = vi.spyOn(h.client, "accounts").mockImplementation(async () => ({
    ...view,
    clis: view.clis.map((g) => ({
      ...g,
      accounts: g.accounts.map((a) =>
        a.id === target.id && running
          ? { ...a, modelJob: { kind: "list" as const, state: "checking" as const } }
          : a,
      ),
    })),
  }));
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <Runtime />
      </StudioProvider>
    </LocaleProvider>,
  );
  expect(await screen.findByText("Getting the list…")).toBeInTheDocument();
  expect(screen.getByRole("button", { name: `Check ${target.label}` })).toBeDisabled();
  running = false;
  await waitFor(() => expect(screen.queryByText("Getting the list…")).toBeNull(), { timeout: 5000 });
  const settled = reads.mock.calls.length;
  await new Promise((resolve) => setTimeout(resolve, 3300));
  expect(reads.mock.calls.length).toBe(settled);
}, 10000);

it("closes remove before announcing a refusal", async () => {
  const { fireEvent } = await import("@testing-library/react");
  const { vi } = await import("vitest");
  const h = createHarness();
  const account = (await h.client.accounts()).clis[0].accounts[0];
  vi.spyOn(h.client, "removeAccount").mockResolvedValue({ kind: "refused", code: "future_code" });
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <Runtime />
      </StudioProvider>
    </LocaleProvider>,
  );
  await manage(account.label);
  fireEvent.click(screen.getByRole("button", { name: `Remove ${account.label}` }));
  fireEvent.click(screen.getByRole("button", { name: `Remove account ${account.label}` }));
  expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  expect(await screen.findByText(/future_code/)).toBeInTheDocument();
});

it.each(["ok", "list_unreadable"] as const)("gets the model list and announces %s", async (code) => {
  const { fireEvent, waitFor } = await import("@testing-library/react");
  const { vi } = await import("vitest");
  const h = createHarness();
  const account = (await h.client.accounts()).clis[1].accounts[0];
  const original = h.client.refreshModels.bind(h.client);
  const refresh = vi.spyOn(h.client, "refreshModels").mockImplementation(async (input, key) => {
    const result = await original(input, key);
    return result.kind === "recorded"
      ? { kind: "recorded", value: { ...result.value, state: "checked", resultCode: code } }
      : result;
  });
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <Runtime />
      </StudioProvider>
    </LocaleProvider>,
  );
  fireEvent.click(await screen.findByRole("button", { name: `Get list ${account.label}` }));
  await waitFor(() =>
    expect(refresh).toHaveBeenCalledWith(
      { id: account.id, revision: account.revision, etag: account.etag },
      expect.any(String),
    ),
  );
  expect(
    await screen.findByText(
      code === "ok"
        ? "Model list updated. New models stay off."
        : /Could not get the list\. The model list could not be read/,
    ),
  ).toBeInTheDocument();
});

it.each(["account_busy", "stale"])("handles refresh %s", async (result) => {
  const { fireEvent } = await import("@testing-library/react");
  const { vi } = await import("vitest");
  const h = createHarness();
  const account = (await h.client.accounts()).clis[1].accounts[0];
  vi.spyOn(h.client, "refreshModels").mockResolvedValue(
    result === "stale" ? { kind: "stale" } : { kind: "refused", code: result },
  );
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <Runtime />
      </StudioProvider>
    </LocaleProvider>,
  );
  fireEvent.click(await screen.findByRole("button", { name: `Get list ${account.label}` }));
  expect(
    await screen.findByText(
      result === "stale" ? "The data changed. Reloaded the latest data." : "The account is busy.",
    ),
  ).toBeInTheDocument();
});

it("uses an accessible switch for automatic account changes", async () => {
  const { fireEvent, waitFor } = await import("@testing-library/react");
  const { vi } = await import("vitest");
  const h = createHarness();
  const group = (await h.client.accounts()).clis[0];
  const change = vi.spyOn(h.client, "setAutoSwitch");
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <Runtime />
      </StudioProvider>
    </LocaleProvider>,
  );
  const toggle = await screen.findByRole("switch", {
    name: "Switch account when quota runs out: Claude",
  });
  expect(toggle).toHaveAttribute("aria-checked", String(group.autoSwitch));
  fireEvent.click(toggle);
  await waitFor(() =>
    expect(change).toHaveBeenCalledWith(
      expect.objectContaining({ cli: group.cli, autoSwitch: !group.autoSwitch }),
      expect.any(String),
    ),
  );
});

it.each(["off", "busy"] as const)("disables refresh when account is %s", async (state) => {
  const h = createHarness();
  const view = await h.client.accounts();
  const account = view.clis[1].accounts[0];
  h.client.accounts = async () => ({
    ...view,
    clis: view.clis.map((g) => ({
      ...g,
      accounts: g.accounts.map((a) =>
        a.id === account.id ? { ...a, state: state === "off" ? "off" : a.state, busy: state === "busy" } : a,
      ),
    })),
  });
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <Runtime />
      </StudioProvider>
    </LocaleProvider>,
  );
  expect(await screen.findByRole("button", { name: `Get list ${account.label}` })).toBeDisabled();
});

it("polls a refresh until the draft finishes", async () => {
  const { fireEvent, waitFor } = await import("@testing-library/react");
  const { vi } = await import("vitest");
  const h = createHarness();
  const account = (await h.client.accounts()).clis[1].accounts[0];
  const original = h.client.refreshModels.bind(h.client);
  let draft: Awaited<ReturnType<typeof h.client.accountDraft>>;
  vi.spyOn(h.client, "refreshModels").mockImplementation(async (input, key) => {
    const result = await original(input, key);
    if (result.kind !== "recorded") return result;
    draft = { ...result.value, state: "checking" };
    return { kind: "recorded", value: draft };
  });
  const read = vi
    .spyOn(h.client, "accountDraft")
    .mockImplementation(async () => ({ ...draft, state: "checked", resultCode: "ok" }));
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <Runtime />
      </StudioProvider>
    </LocaleProvider>,
  );
  fireEvent.click(await screen.findByRole("button", { name: `Get list ${account.label}` }));
  expect(await screen.findByRole("button", { name: `Get list ${account.label}` })).toBeDisabled();
  await waitFor(() => expect(read).toHaveBeenCalled(), { timeout: 4000 });
  expect(await screen.findByText("Model list updated. New models stay off.")).toBeInTheDocument();
}, 6000);

it("disables refresh in read-only mode", async () => {
  const { WritableScope } = await import("@/components/async-state");
  const { AccountList } = await import("./account-list");
  const h = createHarness();
  const accounts = await h.client.accounts();
  const runtime = await h.client.runtime();
  const account = accounts.clis[1].accounts[0];
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <WritableScope writable={false}>
          <AccountList accounts={accounts} runtime={runtime} onReload={() => {}} onReconnect={() => {}} />
        </WritableScope>
      </StudioProvider>
    </LocaleProvider>,
  );
  expect(await screen.findByRole("button", { name: `Get list ${account.label}` })).toBeDisabled();
});

it("changes the account parallel limit with its revision", async () => {
  const { vi } = await import("vitest");
  const h = createHarness();
  const view = await h.client.accounts();
  const account = view.clis[0].accounts[0];
  const set = vi.spyOn(h.client, "setAccountParallel");
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <Runtime />
      </StudioProvider>
    </LocaleProvider>,
  );
  await manage(account.label);
  const field = screen.getByRole("combobox", { name: `Concurrent stages ${account.label}` });
  expect(field).toHaveValue("2");
  fireEvent.change(field, { target: { value: "3" } });
  fireEvent.click(screen.getByRole("button", { name: "Save" }));
  await waitFor(() =>
    expect(set).toHaveBeenCalledWith(
      { id: account.id, revision: account.revision, etag: account.etag, maxParallel: 3 },
      expect.any(String),
    ),
  );
});

it.each([
  [-60_000, "Quota reset, used again when needed"],
  [3_600_000, "Out of quota until"],
])("names the quota state when the reset is %i ms away", async (offset, text) => {
  const h = createHarness();
  const view = await h.client.accounts();
  const id = view.clis[0].accounts[0].id;
  const quotaResetAt = new Date(Date.now() + offset).toISOString();
  h.client.accounts = async () => ({
    ...view,
    clis: view.clis.map((g) => ({
      ...g,
      accounts: g.accounts.map((a) => (a.id === id ? { ...a, state: "quota" as const, quotaResetAt } : a)),
    })),
  });
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <Runtime />
      </StudioProvider>
    </LocaleProvider>,
  );
  expect((await screen.findAllByText(new RegExp(text))).length).toBeGreaterThan(0);
});

it("shows an account action refusal beside that account", async () => {
  const { vi } = await import("vitest");
  const { within } = await import("@testing-library/react");
  const h = createHarness();
  const account = (await h.client.accounts()).clis[0].accounts[0];
  vi.spyOn(h.client, "setAccountEnabled").mockResolvedValue({ kind: "refused", code: "account_busy" });
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <Runtime />
      </StudioProvider>
    </LocaleProvider>,
  );
  const card = (await screen.findByRole("button", { name: `Check ${account.label}` })).closest("li")!;
  await manage(account.label);
  fireEvent.click(screen.getByRole("button", { name: `Turn off ${account.label}` }));
  await waitFor(() => expect(within(card).getByText(/account is busy/i)).toBeInTheDocument());
});

it("retries a lost account action with the same key", async () => {
  const { vi } = await import("vitest");
  const { within } = await import("@testing-library/react");
  const h = createHarness();
  const account = (await h.client.accounts()).clis[0].accounts[0];
  const call = vi.spyOn(h.client, "setAccountEnabled").mockRejectedValue(new Error("response_lost"));
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <Runtime />
      </StudioProvider>
    </LocaleProvider>,
  );
  const card = (await screen.findByRole("button", { name: `Check ${account.label}` })).closest("li")!;
  await manage(account.label);
  fireEvent.click(screen.getByRole("button", { name: `Turn off ${account.label}` }));
  const again = await within(card).findByRole("button", { name: "Retry" });
  expect(again.closest("[role=status]")).toBeNull();
  await waitFor(() => expect(screen.getByRole("button", { name: `Check ${account.label}` })).toBeEnabled());
  fireEvent.click(again);
  await waitFor(() => expect(call).toHaveBeenCalledTimes(2));
  expect(call.mock.calls[1]).toEqual(call.mock.calls[0]);
});

it("asks before turning off a model that work was assigned to", async () => {
  localStorage.setItem("aegisflow.locale", "en");
  const h = createHarness();
  const row = (await h.client.assignments()).rows.find((r) => r.item === "planner")!;
  await h.client.setAssignment(
    { ...row, choices: [{ accountId: "codex-1", model: "sample-strong" }] },
    "key",
  );
  const allowed = async () =>
    (await h.client.accounts()).clis[1].accounts[0].models.find((m) => m.model === "sample-strong")!.allowed;
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <Runtime />
      </StudioProvider>
    </LocaleProvider>,
  );
  fireEvent.click(await screen.findByRole("button", { name: /^Models .*Codex$/ }));
  const toggle = () => fireEvent.click(screen.getByRole("switch", { name: "Allow sample-strong · Codex" }));
  toggle();
  const dialog = await screen.findByRole("dialog");
  expect(dialog).toHaveTextContent("Planner · no other choice, it will wait");
  fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
  expect(await allowed()).toBe(true);
  toggle();
  await screen.findByRole("dialog");
  fireEvent.click(screen.getByRole("button", { name: "Turn off" }));
  await waitFor(async () => expect(await allowed()).toBe(false));
  localStorage.clear();
});
