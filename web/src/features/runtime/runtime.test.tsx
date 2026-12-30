import { act, render, screen, waitFor, within } from "@testing-library/react";
import { expect, it, vi as vitest } from "vitest";
import { LocaleProvider } from "@/lib/i18n/provider";
import { StudioProvider } from "@/lib/studio-provider";
import { createHarness } from "@/lib/fixture/test-harness";
import { Runtime } from "./runtime";
import { en, vi, reasons } from "./messages";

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
  const tools = screen.getByRole("heading", { name: "Command line tools" });
  const region = screen.getByRole("region", { name: "Command line tools" });
  const headers = within(region)
    .getAllByRole("columnheader")
    .slice(1)
    .map((h) => h.textContent);
  for (const row of within(region).getAllByRole("row").slice(1))
    expect(
      Array.from(row.querySelectorAll("td[data-label]"), (cell) => cell.getAttribute("data-label")),
    ).toEqual(headers);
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
  for (const reason of reasons)
    expect(await screen.findByText(messages[`runtime.reason.${reason}`])).toBeInTheDocument();
  expect(screen.getByText(messages["runtime.unknownReason"])).toBeInTheDocument();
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
  expect(await screen.findByText("Claude Code on Linux")).toBeInTheDocument();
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
  expect(await screen.findByText("Claude Code on Linux")).toBeInTheDocument();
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
  expect(
    await screen.findByText(locale === "en" ? "Claude Code on Linux" : "Claude Code trên Linux"),
  ).toBeInTheDocument();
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
  expect(await screen.findByText("Certified: 1.0")).toBeInTheDocument();
  expect(screen.getByText("Installed: 1.1")).toBeInTheDocument();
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
  const tools = await screen.findByRole("region", { name: "Command line tools" });
  expect(within(tools).getByText("Ready to use.")).toBeInTheDocument();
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
  expect(await screen.findByText("Claude Code on Linux")).toBeInTheDocument();
  const before = read.mock.calls.length;
  read.mockRejectedValue(Error());
  await h.createStreamGap();
  await waitFor(() => expect(read.mock.calls.length).toBeGreaterThan(before));
  expect(screen.getByText("Claude Code on Linux")).toBeInTheDocument();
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
