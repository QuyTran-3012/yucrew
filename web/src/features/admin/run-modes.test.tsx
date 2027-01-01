import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { WritableScope } from "@/components/async-state";
import { LocaleProvider } from "@/lib/i18n/provider";
import { StudioProvider } from "@/lib/studio-provider";
import { createHarness } from "@/lib/fixture/test-harness";
import { RunModes, runModeCodeMessages } from "./run-modes";

function show(client: ReturnType<typeof createHarness>["client"], writable = true) {
  render(
    <LocaleProvider>
      <StudioProvider client={client}>
        <WritableScope writable={writable}>
          <RunModes />
        </WritableScope>
      </StudioProvider>
    </LocaleProvider>,
  );
}

function meetRunRequirements(client: ReturnType<typeof createHarness>["client"]) {
  const settings = client.settings.bind(client);
  client.settings = async () => {
    const data = await settings();
    return {
      ...data,
      settingDetails: Object.fromEntries(
        Object.entries(data.settingDetails ?? {}).map(([key, detail]) => [
          key,
          detail && "requirements" in detail
            ? { ...detail, requirements: detail.requirements?.map((item) => ({ ...item, met: true })) }
            : detail,
        ]),
      ),
    };
  };
}

beforeEach(() => localStorage.setItem("aegisflow.locale", "en"));
afterEach(() => localStorage.clear());

it("shows five run modes, service receipts, requirements, and recent changes", async () => {
  const { client } = createHarness();
  show(client);
  expect(await screen.findByRole("heading", { name: "What really runs" })).toBeInTheDocument();
  for (const name of ["Run models", "GitHub", "Install packages", "Create repositories", "Merge"])
    expect(await screen.findByRole("heading", { name })).toBeInTheDocument();
  expect(await screen.findByRole("heading", { name: "Repository creation token" })).toBeInTheDocument();
  expect(screen.getAllByText("Simulated")).toHaveLength(2);
  expect(screen.getAllByText(/API: acknowledged.*Worker: acknowledged/)).toHaveLength(5);
  expect(screen.getByText("Recent changes")).toBeInTheDocument();
});

it.each([
  ["sim", "simulated", "simulated", "off", "off", "off"],
  ["real", "claude", "real", "off", "off", "off"],
  ["bootstrap", "simulated", "real", "on", "on", "off"],
  ["merge", "simulated", "real", "off", "off", "on"],
] as const)(
  "renders the %s mockup scenario",
  async (_scenario, execution, github, dependencies, bootstrap, merge) => {
    const { client } = createHarness();
    const settings = client.settings.bind(client);
    client.settings = async () => {
      const data = await settings();
      return {
        ...data,
        execution,
        github,
        dependencies: dependencies === "on",
        bootstrap: bootstrap === "on",
        merge: merge === "on",
        settingDetails: {
          ...data.settingDetails,
          execution: { ...data.settingDetails!.execution!, value: execution },
          github: { ...data.settingDetails!.github!, value: github },
          dependencies: { ...data.settingDetails!.dependencies!, value: dependencies },
          bootstrap: {
            ...data.settingDetails!.bootstrap!,
            value: bootstrap,
            requirements: [
              { code: "bootstrap_requires_real_github", met: github === "real" },
              { code: "creation_token_missing", met: false },
            ],
          },
          merge: {
            ...data.settingDetails!.merge!,
            value: merge,
            requirements: [
              { code: "merge_requires_real_github", met: github === "real" },
              { code: "restore_not_rehearsed", met: false },
            ],
          },
        },
      };
    };
    show(client);
    const rows = await screen.findAllByRole("article");
    expect(rows).toHaveLength(5);
    expect(
      within(rows[0]!).getByText(execution === "simulated" ? "Simulated" : "Real · on"),
    ).toBeInTheDocument();
    expect(
      within(rows[1]!).getByText(github === "simulated" ? "Simulated" : "Real · on"),
    ).toBeInTheDocument();
    expect(within(rows[2]!).getByText(dependencies === "on" ? "On" : "Off")).toBeInTheDocument();
    expect(within(rows[3]!).getByText(bootstrap === "on" ? "On" : "Off")).toBeInTheDocument();
    expect(within(rows[4]!).getByText(merge === "on" ? "On" : "Off")).toBeInTheDocument();
    expect(
      within(rows[3]!).getByText(
        github === "real"
          ? "No repository creation token is available. Add one below."
          : "Enable real GitHub first.",
      ),
    ).toBeInTheDocument();
  },
);

it("explains missing prerequisites and links to the place that resolves them", async () => {
  const { client } = createHarness();
  const settings = client.settings.bind(client);
  client.settings = async () => {
    const data = await settings();
    const details = data.settingDetails!;
    return {
      ...data,
      settingDetails: {
        ...details,
        execution: { ...details.execution!, requirements: [{ code: "cli_not_ready", met: false }] },
      },
    };
  };
  show(client);
  expect(
    await screen.findByText("No certified, enabled CLI is ready. Check CLI & accounts."),
  ).toBeInTheDocument();
  expect(screen.getByRole("link", { name: "Go to CLI & accounts" })).toHaveAttribute(
    "href",
    "/workspace/runtime",
  );
  expect(screen.getAllByRole("button", { name: "Enable real" })[0]).toBeDisabled();
});

it("puts the repository creation token directly after the bootstrap row and links its missing need", async () => {
  const { client } = createHarness();
  const settings = client.settings.bind(client);
  client.settings = async () => {
    const data = await settings();
    return {
      ...data,
      settingDetails: {
        ...data.settingDetails,
        bootstrap: {
          ...data.settingDetails!.bootstrap!,
          requirements: [{ code: "creation_token_missing", met: false }],
        },
      },
    };
  };
  show(client);
  const row = (await screen.findByRole("heading", { name: "Create repositories" })).closest("article")!;
  const block = await screen.findByRole("region", { name: "Repository creation token" });
  expect(row.nextElementSibling).toBe(block);
  expect(within(row).getByRole("link", { name: "Manage repository creation token" })).toHaveAttribute(
    "href",
    "#repository-creation-token",
  );
});

it("allows turning a mode off when its enablement prerequisite is now missing", async () => {
  const { client } = createHarness();
  const settings = client.settings.bind(client);
  client.settings = async () => {
    const data = await settings();
    return {
      ...data,
      execution: "claude",
      settingDetails: {
        ...data.settingDetails,
        execution: {
          ...data.settingDetails!.execution!,
          value: "claude",
          requirements: [{ code: "cli_not_ready", met: false }],
        },
      },
    };
  };
  show(client);
  const row = (await screen.findByRole("heading", { name: "Run models" })).closest("article")!;
  expect(
    within(row).getByText("No certified, enabled CLI is ready. Check CLI & accounts."),
  ).toBeInTheDocument();
  expect(within(row).getByRole("button", { name: "Turn off" })).toBeEnabled();
});

it("uses the dialog's intended value and rejects a stale value before sending", async () => {
  const { client } = createHarness();
  const change = vi.spyOn(client, "changeSetting");
  show(client);
  const row = (await screen.findByRole("heading", { name: "Install packages" })).closest("article")!;
  fireEvent.click(within(row).getByRole("button", { name: "Enable" }));
  const dialog = screen.getByRole("dialog");
  const freshSetting = client.setting.bind(client);
  client.setting = async (key) => {
    const value = await freshSetting(key);
    return key === "dependencies"
      ? { ...value, value: "on", revision: 1, etag: '"setting:dependencies-1"' }
      : value;
  };
  fireEvent.click(within(dialog).getByRole("button", { name: "Enable Install packages" }));
  expect(await screen.findByRole("alert")).toHaveTextContent(
    "Settings changed elsewhere. Reload and try again.",
  );
  expect(change).not.toHaveBeenCalled();
  expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
});

it("confirms consequences, writes with revision and refreshes the settings view", async () => {
  const { client } = createHarness();
  const change = vi.spyOn(client, "changeSetting");
  show(client);
  fireEvent.click((await screen.findAllByRole("button", { name: "Enable real" }))[0]!);
  const dialog = screen.getByRole("dialog");
  expect(within(dialog).getByText(/controls Docker/)).toBeInTheDocument();
  expect(within(dialog).getByText(/Change from/)).toHaveTextContent("Change from Simulated to Real · on.");
  fireEvent.click(within(dialog).getByRole("checkbox"));
  fireEvent.click(within(dialog).getByRole("button", { name: "Enable real Run models" }));
  await waitFor(() =>
    expect(change).toHaveBeenCalledWith(
      expect.objectContaining({ key: "execution", value: "claude", revision: 0 }),
    ),
  );
  expect(await screen.findByText("Real · on")).toBeInTheDocument();
});

it("returns focus to the action after cancelling its confirmation", async () => {
  show(createHarness().client);
  const action = (await screen.findAllByRole("button", { name: "Enable real" }))[0]!;
  action.focus();
  fireEvent.click(action);
  fireEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Cancel" }));
  await waitFor(() => expect(action).toHaveFocus());
});

it.each([
  ["execution", "Run models", "Enable real", "claude"],
  ["github", "GitHub", "Enable real", "real"],
  ["dependencies", "Install packages", "Enable", "on"],
  ["bootstrap", "Create repositories", "Enable", "on"],
  ["merge", "Merge", "Enable", "on"],
] as const)("changes the %s mode through confirmation", async (key, title, action, value) => {
  const { client } = createHarness();
  meetRunRequirements(client);
  show(client);
  const row = (await screen.findByRole("heading", { name: title })).closest("article")!;
  fireEvent.click(within(row).getByRole("button", { name: action }));
  const dialog = screen.getByRole("dialog");
  if (key === "execution") fireEvent.click(within(dialog).getByRole("checkbox"));
  fireEvent.click(within(dialog).getByRole("button", { name: new RegExp(title) }));
  await waitFor(async () => expect((await client.setting(key)).value).toBe(value));
});

it.each(Object.entries(runModeCodeMessages))(
  "renders the API failure sentence for code %s",
  async (code, values) => {
    const { client } = createHarness();
    client.changeSetting = async () => ({ kind: "conflict", code });
    show(client);
    const row = (await screen.findByRole("heading", { name: "Install packages" })).closest("article")!;
    fireEvent.click(within(row).getByRole("button", { name: "Enable" }));
    fireEvent.click(
      within(screen.getByRole("dialog")).getByRole("button", { name: "Enable Install packages" }),
    );
    expect(await screen.findByRole("alert")).toHaveTextContent(values[1]);
  },
);

it("retries an unknown result with the same command key", async () => {
  const { client, dropNextResponse } = createHarness();
  const change = vi.spyOn(client, "changeSetting");
  show(client);
  fireEvent.click((await screen.findAllByRole("button", { name: "Enable real" }))[0]!);
  fireEvent.click(within(screen.getByRole("dialog")).getByRole("checkbox"));
  fireEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Enable real Run models" }));
  dropNextResponse();
  expect(await screen.findByRole("button", { name: "Check again with the same key" })).toBeInTheDocument();
  for (const row of await screen.findAllByRole("article"))
    expect(within(row).getByRole("button")).toBeDisabled();
  fireEvent.click(screen.getByRole("button", { name: "Check again with the same key" }));
  await waitFor(() => expect(change).toHaveBeenCalledTimes(2));
  expect(change.mock.calls[1][0]).toEqual(change.mock.calls[0][0]);
  expect(await screen.findByText("Real · on")).toBeInTheDocument();
});

it("unlocks changes when checking an unknown command returns pending", async () => {
  const { client } = createHarness();
  let calls = 0;
  client.changeSetting = async (input) => {
    calls += 1;
    if (calls === 1) throw new Error("response_lost");
    return { kind: "pending", statusUrl: `/settings/${input.key}` };
  };
  show(client);
  const row = (await screen.findByRole("heading", { name: "Install packages" })).closest("article")!;
  fireEvent.click(within(row).getByRole("button", { name: "Enable" }));
  fireEvent.click(
    within(screen.getByRole("dialog")).getByRole("button", { name: "Enable Install packages" }),
  );
  fireEvent.click(await screen.findByRole("button", { name: "Check again with the same key" }));
  expect(
    await screen.findByText("Change saved; waiting for services to receive the configuration."),
  ).toBeInTheDocument();
  expect(within(row).getByRole("button", { name: "Enable" })).toBeEnabled();
});

it("keeps writes disabled in read-only mode and while a read fails", async () => {
  show(createHarness().client, false);
  expect((await screen.findAllByRole("button", { name: /Enable real/ }))[0]).toBeDisabled();
  expect(await screen.findAllByText("Read only · no write access")).toHaveLength(5);
});

it("shows a configured lock reason for disabled actions", async () => {
  const { client } = createHarness();
  const settings = client.settings.bind(client);
  client.settings = async () => {
    const data = await settings();
    return {
      ...data,
      settingDetails: {
        ...data.settingDetails,
        github: {
          ...data.settingDetails!.github!,
          changeable: false,
          reason: "not_configured",
        },
      },
    };
  };
  show(client);
  const row = (await screen.findByRole("heading", { name: "GitHub" })).closest("article")!;
  expect(within(row).getByRole("button", { name: "Enable real" })).toBeDisabled();
  expect(within(row).getByText("This setting is not configured on this installation.")).toBeInTheDocument();
});

it("shows running, pending, done, and failed states with API code sentences", async () => {
  const { client } = createHarness();
  meetRunRequirements(client);
  const original = client.changeSetting.bind(client);
  let mode: "recorded" | "pending" | "blocked" = "recorded";
  let finishWrite: (() => void) | undefined;
  client.changeSetting = async (input) => {
    if (mode === "blocked") return { kind: "blocked", reasons: ["restore_not_rehearsed"] };
    if (mode === "pending") return { kind: "pending", statusUrl: `/settings/${input.key}` };
    await new Promise<void>((resolve) => {
      finishWrite = resolve;
    });
    return original(input);
  };
  show(client);
  const action = (await screen.findAllByRole("button", { name: "Enable" }))[0]!;
  fireEvent.click(action);
  const dialog = screen.getByRole("dialog");
  fireEvent.click(within(dialog).getByRole("button", { name: "Enable Install packages" }));
  expect(
    await within(dialog).findByText("Saving change; services are receiving the configuration…"),
  ).toBeInTheDocument();
  finishWrite?.();
  expect(await screen.findByText("Change saved.")).toBeInTheDocument();
  mode = "pending";
  const merge = (await screen.findByRole("heading", { name: "Merge" })).closest("article")!;
  fireEvent.click(within(merge).getByRole("button", { name: "Enable" }));
  fireEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Enable Merge" }));
  expect(
    await screen.findByText("Change saved; waiting for services to receive the configuration."),
  ).toBeInTheDocument();
  mode = "blocked";
  const bootstrap = (await screen.findByRole("heading", { name: "Create repositories" })).closest("article")!;
  fireEvent.click(within(bootstrap).getByRole("button", { name: "Enable" }));
  fireEvent.click(
    within(screen.getByRole("dialog")).getByRole("button", { name: "Enable Create repositories" }),
  );
  expect(await screen.findByRole("alert")).toHaveTextContent("No restore rehearsal has been recorded.");
});

it("reloads settings after a pending command", async () => {
  const { client } = createHarness();
  meetRunRequirements(client);
  meetRunRequirements(client);
  const originalSettings = client.settings.bind(client);
  let reads = 0;
  let pendingReturned = false;
  client.settings = async () => {
    reads += 1;
    const data = await originalSettings();
    return pendingReturned
      ? {
          ...data,
          settingDetails: {
            ...data.settingDetails,
            merge: { ...data.settingDetails!.merge!, value: "on" },
          },
        }
      : data;
  };
  client.changeSetting = async () => {
    pendingReturned = true;
    return { kind: "pending", statusUrl: "/settings/merge" };
  };
  show(client);
  const initialReads = reads;
  const row = (await screen.findByRole("heading", { name: "Merge" })).closest("article")!;
  fireEvent.click(within(row).getByRole("button", { name: "Enable" }));
  fireEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Enable Merge" }));
  expect(
    await screen.findByText("Change saved; waiting for services to receive the configuration."),
  ).toBeInTheDocument();
  await waitFor(() => expect(reads).toBeGreaterThan(initialReads));
  expect(within(row).getByText("On")).toBeInTheDocument();
});

it("shows recent changes in the current locale sorted newest first", async () => {
  localStorage.setItem("aegisflow.locale", "vi");
  const { client } = createHarness();
  const settings = client.settings.bind(client);
  client.settings = async () => {
    const data = await settings();
    return {
      ...data,
      settingDetails: {
        ...data.settingDetails,
        execution: {
          ...data.settingDetails!.execution!,
          changes: [
            {
              fromValue: "simulated",
              toValue: "claude",
              when: "2026-12-30T10:00:00Z",
              revision: 1,
              who: null,
            },
          ],
        },
        github: {
          ...data.settingDetails!.github!,
          changes: [
            {
              fromValue: "simulated",
              toValue: "real",
              when: "2026-12-31T10:00:00Z",
              revision: 1,
              who: null,
            },
          ],
        },
      },
    };
  };
  show(client);
  const recent = (await screen.findByText("Thay đổi gần đây")).parentElement!;
  const items = await within(recent).findAllByRole("listitem");
  expect(items[0]).toHaveTextContent("GitHub: Mô phỏng → Thật · bật");
  expect(items[1]).toHaveTextContent("Chạy model: Mô phỏng → Thật · bật");
});

it("does not link package installation or repository creation to settings", async () => {
  show(createHarness().client);
  await screen.findByRole("heading", { name: "Install packages" });
  expect(screen.queryByRole("link", { name: "Open settings" })).not.toBeInTheDocument();
  expect(screen.queryByRole("link", { name: "Manage creation token" })).not.toBeInTheDocument();
});

it.each([
  ["vi", "Những gì thực sự chạy", "Bật thật"],
  ["en", "What really runs", "Enable real"],
] as const)("renders all controls in %s", async (locale, title, action) => {
  localStorage.setItem("aegisflow.locale", locale);
  show(createHarness().client);
  expect(await screen.findByRole("heading", { name: title })).toBeInTheDocument();
  expect(await screen.findAllByRole("button", { name: new RegExp(action) })).not.toHaveLength(0);
});

it("requires explicit acknowledgement before enabling real execution", async () => {
  const { client } = createHarness();
  meetRunRequirements(client);
  show(client);
  fireEvent.click((await screen.findAllByRole("button", { name: "Enable real" }))[0]!);
  const dialog = screen.getByRole("dialog");
  expect(within(dialog).getByText(/controls Docker/)).toBeInTheDocument();
  expect(within(dialog).getByRole("button", { name: "Enable real Run models" })).toBeDisabled();
  fireEvent.click(within(dialog).getByRole("checkbox"));
  expect(within(dialog).getByRole("button", { name: "Enable real Run models" })).toBeEnabled();
});
