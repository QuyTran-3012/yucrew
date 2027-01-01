import { act, render, screen, waitFor, within } from "@testing-library/react";
import { expect, it, vi as vitest } from "vitest";
import { LocaleProvider } from "@/lib/i18n/provider";
import { StudioProvider } from "@/lib/studio-provider";
import { createHarness } from "@/lib/fixture/test-harness";
import { Runtime } from "./runtime";
import { en, vi, reasons } from "./messages";

it.each(["en", "vi"] as const)("offers the card actions for supported Linux CLIs in %s", async (locale) => {
  localStorage.setItem("aegisflow.locale", locale);
  const h = createHarness();
  const sample = await h.client.runtime();
  const codex = sample.profiles.find((profile) => profile.cli === "codex")!;
  expect(codex.lockReasons).toEqual(["not_certified", "probe_stale"]);
  expect(codex.status).toBe("blocked");
  expect(codex.report).toBeNull();
  const claude = sample.profiles.find((profile) => profile.cli === "claude")!;
  expect(claude.lockReasons).toEqual(["not_certified", "not_enabled", "probe_stale"]);
  expect(claude.certifiedAt).toBeNull();
  h.client.runtime = async () => ({
    ...sample,
    profiles: [{ ...claude, lockReasons: ["not_certified", "disabled", "not_enabled"] }],
  });
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <Runtime />
      </StudioProvider>
    </LocaleProvider>,
  );
  const { fireEvent } = await import("@testing-library/react");
  fireEvent.click(await screen.findByRole("tab", { name: /CLI and scheduling|CLI và điều phối/ }));
  const messages = locale === "en" ? en : vi;
  for (const reason of ["not_certified", "disabled", "not_enabled"] as const) {
    const sentence = screen.getByText(messages[`runtime.reason.${reason}`]);
    expect(sentence).not.toHaveTextContent(/\.\/yucrew (enable|certify)/);
    expect(sentence).toHaveTextContent(locale === "en" ? /Check|Enable/ : /Kiểm|Bật/);
  }
  expect(messages["runtime.reason.not_supported"]).toContain(
    locale === "en" ? "Codex on Linux" : "Codex trên Linux",
  );
  expect(messages["runtime.reason.service_paused"]).toContain("./yucrew admin service-resume");
  localStorage.clear();
});

it("translates every lock reason in both languages", () => {
  for (const reason of reasons) {
    expect(en[`runtime.reason.${reason}`]).toBeTruthy();
    expect(vi[`runtime.reason.${reason}`]).toBeTruthy();
  }
});
it("shows sections in order and opens the add menu", async () => {
  localStorage.setItem("aegisflow.locale", "en");
  const h = createHarness();
  const { fireEvent } = await import("@testing-library/react");
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <Runtime />
      </StudioProvider>
    </LocaleProvider>,
  );
  const running = await screen.findByRole("heading", { name: "Running now" });
  const routes = screen.getByRole("link", { name: "Assignments" });
  expect(routes).toHaveAttribute("href", "/workspace/assignments");
  fireEvent.click(await screen.findByRole("tab", { name: /CLI and scheduling|CLI và điều phối/ }));
  const tools = screen.getByRole("heading", { name: "Command line tools" });
  const sandbox = screen.getByRole("heading", { name: "Sandbox" });
  expect(routes.compareDocumentPosition(running) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  expect(running.compareDocumentPosition(tools) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  expect(tools.compareDocumentPosition(sandbox) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  const add = screen.getByRole("button", { name: "Add account" });
  fireEvent.click(add);
  expect(await screen.findByText(/Sign in with a Claude plan/)).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
  await new Promise((resolve) => requestAnimationFrame(resolve));
  expect(add).toHaveFocus();
  localStorage.clear();
});

it("shows the CLI certification cards, case report, terms gate and enable switch", async () => {
  localStorage.setItem("aegisflow.locale", "en");
  const h = createHarness();
  const { fireEvent } = await import("@testing-library/react");
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <Runtime />
      </StudioProvider>
    </LocaleProvider>,
  );
  fireEvent.click(await screen.findByRole("tab", { name: /CLI and scheduling/ }));
  expect(await screen.findByRole("heading", { name: "Claude Code · Linux" })).toBeInTheDocument();
  expect(screen.getByRole("heading", { name: "Codex · Linux" })).toBeInTheDocument();
  expect(screen.getAllByText("Certification report")).toHaveLength(2);
  expect(screen.getAllByRole("button", { name: "Check" })).toHaveLength(2);
  expect(
    screen
      .getAllByRole("checkbox", { name: /read the current terms/i })
      .every((input) => (input as HTMLInputElement).disabled),
  ).toBe(true);
  expect(screen.getByRole("button", { name: "Enable Claude Code" })).toBeDisabled();
  localStorage.clear();
});

it.each(["en", "vi"] as const)("distinguishes CLI cards by operating system in %s", async (locale) => {
  localStorage.setItem("aegisflow.locale", locale);
  const h = createHarness();
  const original = await h.client.runtime();
  h.client.runtime = async () => ({
    ...original,
    profiles: [
      { ...original.profiles[0], id: "claude-linux", os: "linux" },
      { ...original.profiles[0], id: "claude-windows", os: "windows" },
      { ...original.profiles[0], id: "claude-wsl2", os: "wsl2" },
      { ...original.profiles[0], id: "agy-linux", cli: "agy", os: "linux" },
    ],
  });
  const { fireEvent } = await import("@testing-library/react");
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <Runtime />
      </StudioProvider>
    </LocaleProvider>,
  );
  fireEvent.click(await screen.findByRole("tab", { name: /CLI and scheduling|CLI và điều phối/ }));
  for (const system of ["Linux", "Windows", "WSL2"]) {
    expect(await screen.findByRole("heading", { name: `Claude Code · ${system}` })).toBeInTheDocument();
  }
  // Antigravity is not Codex: a third CLI must carry its own name.
  expect(screen.queryByRole("heading", { name: "Codex · Linux" })).not.toBeInTheDocument();
  expect(screen.getByRole("heading", { name: "Antigravity · Linux" })).toBeInTheDocument();
  localStorage.clear();
});

it("confirms CLI disable, preserves running stages, and returns focus after close", async () => {
  localStorage.setItem("aegisflow.locale", "en");
  const h = createHarness();
  const original = await h.client.runtime();
  h.client.runtime = async () => ({
    ...original,
    profiles: [{ ...original.profiles[0], status: "enabled", runningStages: 2 }],
  });
  const action = vitest.fn(async () => {});
  h.client.runtimeProfile = action;
  const { fireEvent } = await import("@testing-library/react");
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <Runtime />
      </StudioProvider>
    </LocaleProvider>,
  );
  fireEvent.click(await screen.findByRole("tab", { name: /CLI and scheduling/ }));
  const disable = await screen.findByRole("button", { name: "Turn off Claude Code" });
  fireEvent.click(disable);
  const dialog = screen.getByRole("dialog", { name: "Disable CLI?" });
  expect(
    within(dialog).getByText("Running stages continue; new stages wait until you enable the CLI again."),
  ).toBeVisible();
  fireEvent.click(within(dialog).getByRole("button", { name: "Confirm" }));
  await waitFor(() => expect(action).toHaveBeenCalledOnce());
  await waitFor(() => expect(disable).toHaveFocus());
  localStorage.clear();
});

it.each([
  "profile_not_found",
  "profile_not_certified",
  "version_changed",
  "terms_not_accepted",
  "exceptions_not_accepted",
  "idempotency_conflict",
  "stale",
  "precondition_required",
  "response_lost",
  "offline",
  "not_allowed",
  "docker_error",
  "certify_image_missing",
  "cleanup_changed",
  "not_supported",
  "already_running",
  "expired",
  "not_found",
])("shows an actionable sentence for CLI command code %s", async (code) => {
  localStorage.setItem("aegisflow.locale", "en");
  const h = createHarness();
  const original = await h.client.runtime();
  h.client.runtime = async () => ({
    ...original,
    profiles: [{ ...original.profiles[0], status: "enabled", runningStages: 0 }],
  });
  h.client.runtimeProfile = async () => {
    throw new Error(code);
  };
  const { fireEvent } = await import("@testing-library/react");
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <Runtime />
      </StudioProvider>
    </LocaleProvider>,
  );
  fireEvent.click(await screen.findByRole("tab", { name: /CLI and scheduling/ }));
  fireEvent.click(await screen.findByRole("button", { name: "Turn off Claude Code" }));
  fireEvent.click(screen.getByRole("dialog", { name: "Disable CLI?" }).querySelector("button")!);
  const alert = await screen.findByRole("alert");
  expect(alert.textContent).toBeTruthy();
  expect(alert.textContent).not.toMatch(/^[a-z_]+$/);
  localStorage.clear();
});

it.each(["en", "vi"] as const)("renders every reason and a neutral unknown in %s", async (locale) => {
  localStorage.setItem("aegisflow.locale", locale);
  const h = createHarness();
  const original = await h.client.runtime();
  h.client.runtime = async () => ({
    ...original,
    profiles: [{ ...original.profiles[0], lockReasons: [...reasons, "future_reason"] }],
  });
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <Runtime />
      </StudioProvider>
    </LocaleProvider>,
  );
  const messages = locale === "en" ? en : vi;
  const { fireEvent } = await import("@testing-library/react");
  fireEvent.click(await screen.findByRole("tab", { name: /CLI and scheduling|CLI và điều phối/ }));
  for (const reason of reasons)
    expect(await screen.findByText(messages[`runtime.reason.${reason}`])).toBeInTheDocument();
  expect(
    screen.getByText(locale === "en" ? "Locked for an unknown reason." : "Đang bị khóa vì lý do chưa biết."),
  ).toBeInTheDocument();
  expect(screen.queryByText("future_reason")).not.toBeInTheDocument();
  localStorage.clear();
});
it("shows empty sections and no worker", async () => {
  const h = createHarness();
  h.client.runtime = async () => ({
    running: [],
    runningTotal: 0,
    profiles: [],
    accounts: [],
    routes: [],
    roles: [],
    rolesProblem: null,
    quota: [],
    slots: { inUse: null, limit: 3 },
  });
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <Runtime />
      </StudioProvider>
    </LocaleProvider>,
  );
  const { fireEvent } = await import("@testing-library/react");
  fireEvent.click(await screen.findByRole("tab", { name: /CLI and scheduling|CLI và điều phối/ }));
  expect(await screen.findByText(en["runtime.emptyProfiles"])).toBeInTheDocument();
  expect(screen.getByText("Nothing is running")).toBeInTheDocument();
  expect(screen.getByText(en["runtime.noWorker"])).toBeInTheDocument();
});
it("unlocks by itself once the worker is back", async () => {
  localStorage.setItem("aegisflow.locale", "en");
  const h = createHarness();
  const original = await h.client.runtime();
  let back = false;
  h.client.runtime = async () =>
    back ? original : { ...original, slots: { ...original.slots, inUse: null } };
  const timers = vitest.spyOn(window, "setInterval");
  const cleared = vitest.spyOn(window, "clearInterval");
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <Runtime />
      </StudioProvider>
    </LocaleProvider>,
  );
  expect(await screen.findByText(en["runtime.noWorker"])).toBeInTheDocument();
  const add = screen.getByRole("button", { name: "Add account" });
  expect(add).toBeDisabled();
  const asked = timers.mock.calls.findLastIndex(([, delay]) => delay === 5000);
  const again = timers.mock.calls[asked][0] as () => void;
  const timer = timers.mock.results[asked].value;
  back = true;
  act(() => again());
  await waitFor(() => expect(add).toBeEnabled());
  // Có worker rồi thì không hỏi thêm.
  expect(cleared).toHaveBeenCalledWith(timer);
  timers.mockRestore();
  cleared.mockRestore();
  localStorage.clear();
});
it("retries a failed runtime read", async () => {
  const h = createHarness();
  const original = h.client.runtime.bind(h.client);
  let calls = 0;
  h.client.runtime = async () => {
    if (++calls === 1) throw Error();
    return original();
  };
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <Runtime />
      </StudioProvider>
    </LocaleProvider>,
  );
  const { fireEvent } = await import("@testing-library/react");
  fireEvent.click(await screen.findByRole("button", { name: /try again/i }));
  fireEvent.click(await screen.findByRole("tab", { name: /CLI and scheduling/ }));
  expect(await screen.findByRole("heading", { name: "Claude Code · Linux" })).toBeInTheDocument();
});
it.each(["en", "vi"] as const)("shows managed accounts and choices in %s", async (locale) => {
  localStorage.setItem("aegisflow.locale", locale);
  const h = createHarness();
  const account = (await h.client.accounts()).clis[0].accounts[0];
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <Runtime />
      </StudioProvider>
    </LocaleProvider>,
  );
  expect((await screen.findAllByText(account.label)).length).toBeGreaterThan(0);
  expect(
    screen.getByRole("link", { name: locale === "en" ? "Assignments" : "Phân công" }),
  ).toBeInTheDocument();
  expect(screen.queryByText(account.id)).not.toBeInTheDocument();
  localStorage.clear();
});
it("retains data when offline", async () => {
  const h = createHarness();
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <Runtime />
      </StudioProvider>
    </LocaleProvider>,
  );
  const { fireEvent } = await import("@testing-library/react");
  fireEvent.click(await screen.findByRole("tab", { name: /CLI and scheduling/ }));
  expect(await screen.findByRole("heading", { name: "Claude Code · Linux" })).toBeInTheDocument();
  window.dispatchEvent(new Event("offline"));
  expect(await screen.findByText(/offline/i)).toBeInTheDocument();
});
it.each(["en", "vi"] as const)("shows a loading indicator in %s", async (locale) => {
  localStorage.setItem("aegisflow.locale", locale);
  const h = createHarness();
  h.client.runtime = () => new Promise(() => {});
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <Runtime />
      </StudioProvider>
    </LocaleProvider>,
  );
  expect(
    await screen.findByRole("status", { name: locale === "en" ? "Loading" : "Đang tải" }),
  ).toBeInTheDocument();
  localStorage.clear();
});
it.each(["en", "vi"] as const)("shows stale data in %s", async (locale) => {
  localStorage.setItem("aegisflow.locale", locale);
  const h = createHarness();
  render(
    <LocaleProvider>
      <StudioProvider client={h.client} scenario="stale">
        <Runtime />
      </StudioProvider>
    </LocaleProvider>,
  );
  expect(
    await screen.findByText(locale === "en" ? "Syncing updated data" : "Đang đồng bộ dữ liệu mới"),
  ).toBeInTheDocument();
  const { fireEvent } = await import("@testing-library/react");
  fireEvent.click(await screen.findByRole("tab", { name: /CLI and scheduling|CLI và điều phối/ }));
  expect(await screen.findByRole("heading", { name: "Claude Code · Linux" })).toBeInTheDocument();
  localStorage.clear();
});
it("shows certification report date and versions", async () => {
  const h = createHarness();
  const original = await h.client.runtime();
  h.client.runtime = async () => ({
    ...original,
    profiles: [
      {
        ...original.profiles[0],
        certifiedAt: "2025-01-02T12:00:00Z",
        checkedAt: null,
        certifiedVersion: "1.0",
        installedVersion: "1.1",
      },
    ],
  });
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <Runtime />
      </StudioProvider>
    </LocaleProvider>,
  );
  const { fireEvent } = await import("@testing-library/react");
  fireEvent.click(await screen.findByRole("tab", { name: /CLI and scheduling/ }));
  expect(await screen.findByText(/Checked: 1\.0/)).toBeInTheDocument();
  expect(screen.getByText(/Installed: 1\.1/)).toBeInTheDocument();
  expect(screen.getByText(/Jan 2, 2025/)).toBeInTheDocument();
});
it.each(["en", "vi"] as const)("shows empty accounts and profiles in %s", async (locale) => {
  localStorage.setItem("aegisflow.locale", locale);
  const h = createHarness();
  const view = await h.client.accounts();
  h.client.accounts = async () => ({ ...view, clis: view.clis.map((g) => ({ ...g, accounts: [] })) });
  const original = await h.client.runtime();
  h.client.runtime = async () => ({ ...original, profiles: [], slots: { inUse: null, limit: 3 } });
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <Runtime />
      </StudioProvider>
    </LocaleProvider>,
  );
  const messages = locale === "en" ? en : vi;
  expect(await screen.findByText(messages["runtime.emptyProfiles"])).toBeInTheDocument();
  expect(
    screen.getByRole("heading", { name: locale === "en" ? "No accounts yet" : "Chưa có tài khoản" }),
  ).toBeInTheDocument();
  expect(screen.getByText(messages["runtime.noWorker"])).toBeInTheDocument();
  expect(
    screen.getByRole("button", { name: locale === "en" ? "Add account" : "Thêm tài khoản" }),
  ).toBeDisabled();
  expect(
    screen.queryByRole("link", { name: locale === "en" ? "Assignments" : "Phân công" }),
  ).not.toBeInTheDocument();
  localStorage.clear();
});
it.each(["en", "vi"] as const)("shows a load error in %s", async (locale) => {
  localStorage.setItem("aegisflow.locale", locale);
  const h = createHarness();
  h.client.runtime = async () => {
    throw Error();
  };
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <Runtime />
      </StudioProvider>
    </LocaleProvider>,
  );
  expect(
    await screen.findByRole("button", { name: locale === "en" ? "Try again" : "Thử lại" }),
  ).toBeInTheDocument();
  localStorage.clear();
});
it("says an enabled CLI without locks is ready", async () => {
  const h = createHarness();
  const original = await h.client.runtime();
  h.client.runtime = async () => ({
    ...original,
    profiles: [{ ...original.profiles[0], status: "enabled", lockReasons: [] }],
  });
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <Runtime />
      </StudioProvider>
    </LocaleProvider>,
  );
  const { fireEvent } = await import("@testing-library/react");
  fireEvent.click(await screen.findByRole("tab", { name: /CLI and scheduling/ }));
  expect(await screen.findByText("Ready to use.")).toBeInTheDocument();
});

it("shows running attempts, link, and remaining count", async () => {
  localStorage.setItem("aegisflow.locale", "en");
  const h = createHarness();
  const original = await h.client.runtime();
  h.client.runtime = async () => ({
    ...original,
    runningTotal: 53,
    running: [
      {
        projectId: "project-a",
        projectName: "Alpha",
        requestKey: "REQ-1",
        stageId: original.routes[0].id,
        taskKey: null,
        cli: "claude",
        model: "example",
        accountLabel: null,
        startedAt: "2026-01-01T00:00:00Z",
        heartbeatAt: null,
      },
    ],
  });
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <Runtime />
      </StudioProvider>
    </LocaleProvider>,
  );
  expect(await screen.findByRole("link", { name: /Alpha · REQ-1/ })).toHaveAttribute(
    "href",
    "/runs/REQ-1?project=project-a",
  );
  expect(screen.getByText("and 52 more")).toBeInTheDocument();
  localStorage.clear();
});

it("reloads account data on a new stream sequence and keeps stale data after a failed read", async () => {
  const { waitFor } = await import("@testing-library/react");
  const { vi } = await import("vitest");
  const h = createHarness();
  const read = vi.spyOn(h.client, "accounts");
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <Runtime />
      </StudioProvider>
    </LocaleProvider>,
  );
  const { fireEvent } = await import("@testing-library/react");
  fireEvent.click(await screen.findByRole("tab", { name: /CLI and scheduling/ }));
  expect(await screen.findByRole("heading", { name: "Claude Code · Linux" })).toBeInTheDocument();
  const before = read.mock.calls.length;
  read.mockRejectedValue(Error());
  await h.createStreamGap();
  await waitFor(() => expect(read.mock.calls.length).toBeGreaterThan(before));
  expect(screen.getByRole("heading", { name: "Claude Code · Linux" })).toBeInTheDocument();
  expect(await screen.findByText(/syncing updated data/i)).toBeInTheDocument();
});

it("places accounts and CLI cards in tabs and flags blocked profiles", async () => {
  window.history.replaceState(null, "", "/workspace/runtime");
  const h = createHarness();
  const original = await h.client.runtime();
  h.client.runtime = async () => ({
    ...original,
    profiles: [{ ...original.profiles[0], status: "blocked" }],
  });
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <Runtime />
      </StudioProvider>
    </LocaleProvider>,
  );
  const accounts = await screen.findByRole("tab", { name: "Accounts" });
  const cli = screen.getByRole("tab", { name: /CLI and scheduling 1 to check/ });
  expect(accounts).toHaveAttribute("aria-selected", "true");
  const accountPanel = document.getElementById(accounts.getAttribute("aria-controls")!)!;
  const cliPanel = document.getElementById(cli.getAttribute("aria-controls")!)!;
  expect(within(accountPanel).getByRole("link", { name: "Assignments" })).toBeInTheDocument();
  expect(within(cliPanel).getByRole("heading", { name: "Running now" })).toBeInTheDocument();
  expect(within(cliPanel).getByRole("heading", { name: "Command line tools" })).toBeInTheDocument();
  expect(within(cliPanel).getByRole("heading", { name: "Sandbox" })).toBeInTheDocument();
});

it("does not mark CLI profiles that are enabled", async () => {
  window.history.replaceState(null, "", "/workspace/runtime");
  const h = createHarness();
  const original = await h.client.runtime();
  h.client.runtime = async () => ({
    ...original,
    profiles: original.profiles.map((p) => ({ ...p, status: "enabled" })),
  });
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <Runtime />
      </StudioProvider>
    </LocaleProvider>,
  );
  expect(await screen.findByRole("tab", { name: "CLI and scheduling" })).toBeInTheDocument();
});
