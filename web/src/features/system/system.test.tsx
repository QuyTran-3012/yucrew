import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { createHarness } from "@/lib/fixture/test-harness";
import { LocaleProvider } from "@/lib/i18n/provider";
import { StudioProvider } from "@/lib/studio-provider";
import { System } from "./system";

it.each(["en", "vi"] as const)("renders services and cleanup in %s", async (locale) => {
  localStorage.setItem("aegisflow.locale", locale);
  const client = createHarness().client;
  render(
    <LocaleProvider>
      <StudioProvider client={client}>
        <System />
      </StudioProvider>
    </LocaleProvider>,
  );
  expect(await screen.findByText("Database")).toBeVisible();
  fireEvent.click(
    screen.getByRole("button", { name: locale === "vi" ? "Xem và dọn đồ thừa" : "Review and clean" }),
  );
  expect(await screen.findByText("Unused image", { exact: false })).toBeVisible();
  expect(screen.getByRole("checkbox")).toBeChecked();
  expect(
    screen.getByText(locale === "vi" ? "Dữ liệu không bao giờ bị xóa ở đây." : "Data is never deleted here."),
  ).toBeVisible();
  localStorage.clear();
});
it("shows a polite unsupported message", async () => {
  localStorage.setItem("aegisflow.locale", "en");
  const client = createHarness().client;
  client.system = async () => ({ kind: "not_supported" });
  render(
    <LocaleProvider>
      <StudioProvider client={client}>
        <System />
      </StudioProvider>
    </LocaleProvider>,
  );
  expect(await screen.findByText("This server does not support the system page yet.")).toBeVisible();
  expect(screen.getByRole("heading", { name: "Docker & system" })).toBeVisible();
  expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  localStorage.clear();
});
it("disables management for a stale view", async () => {
  localStorage.setItem("aegisflow.locale", "en");
  const client = createHarness().client;
  const initial = await client.system();
  if (initial.kind !== "done") throw Error();
  client.system = async () => ({ kind: "done", value: { ...initial.value, stale: true } });
  render(
    <LocaleProvider>
      <StudioProvider client={client}>
        <System />
      </StudioProvider>
    </LocaleProvider>,
  );
  await waitFor(() => expect(screen.getByRole("button", { name: "Check again" })).toBeDisabled());
  expect(screen.getByRole("status")).toHaveTextContent("not responding");
  expect(screen.getAllByRole("button", { name: "Log" })[0]).toBeDisabled();
  localStorage.clear();
});
it("defaults to waiting for worker stages and sends the revision", async () => {
  localStorage.setItem("aegisflow.locale", "en");
  const client = createHarness().client;
  let mode = "";
  let etag = "";
  client.systemAction = async (_id, _action, nextMode, nextEtag) => {
    mode = nextMode;
    etag = nextEtag;
    return { commandId: "command" };
  };
  render(
    <LocaleProvider>
      <StudioProvider client={client}>
        <System />
      </StudioProvider>
    </LocaleProvider>,
  );
  await screen.findByText("Worker");
  const worker = screen.getByText("Worker").closest("div")!.parentElement!;
  fireEvent.click(worker.querySelector("button")!.nextElementSibling as HTMLElement);
  expect(screen.getByText("Running stages:")).toBeVisible();
  expect(screen.getByRole("radio", { name: /When they are done/ })).toBeChecked();
  fireEvent.click(screen.getByRole("dialog").querySelectorAll("button")[1]);
  await waitFor(() => expect(mode).toBe("wait"));
  expect(etag).toBe('"1"');
  localStorage.clear();
});
it("reloads cleanup after it changes", async () => {
  localStorage.setItem("aegisflow.locale", "en");
  const client = createHarness().client;
  let calls = 0;
  const load = client.systemCleanup;
  client.systemCleanup = async () => {
    calls++;
    return load();
  };
  client.systemClean = async () => {
    throw new Error("cleanup_changed");
  };
  render(
    <LocaleProvider>
      <StudioProvider client={client}>
        <System />
      </StudioProvider>
    </LocaleProvider>,
  );
  fireEvent.click(await screen.findByRole("button", { name: "Review and clean" }));
  await screen.findByText("Unused image", { exact: false });
  fireEvent.click(screen.getByRole("button", { name: /^Clean 1/ }));
  await waitFor(() => expect(calls).toBe(2));
  expect(screen.getByRole("dialog")).toHaveTextContent("The list changed and was reloaded.");
  localStorage.clear();
});

it("keeps an action key on retry", async () => {
  localStorage.setItem("aegisflow.locale", "en");
  const client = createHarness().client;
  const keys: string[] = [];
  client.systemAction = async (_id, _action, _mode, _etag, key) => {
    keys.push(key);
    throw new Error("manager_offline");
  };
  render(
    <LocaleProvider>
      <StudioProvider client={client}>
        <System />
      </StudioProvider>
    </LocaleProvider>,
  );
  await screen.findByText("Worker");
  const worker = screen.getByText("Worker").closest("div")!.parentElement!;
  fireEvent.click(worker.querySelector("button")!.nextElementSibling as HTMLElement);
  fireEvent.click(screen.getByRole("dialog").querySelectorAll("button")[1]);
  await screen.findByText("The Docker manager is offline.");
  fireEvent.click(screen.getByRole("dialog").querySelectorAll("button")[1]);
  await waitFor(() => expect(keys).toHaveLength(2));
  expect(keys[0]).toBe(keys[1]);
  localStorage.clear();
});

it("announces the reason when a watched command fails", async () => {
  localStorage.setItem("aegisflow.locale", "en");
  const client = createHarness().client;
  client.systemCommand = async () => ({ state: "failed", code: "docker_error" });
  render(
    <LocaleProvider>
      <StudioProvider client={client}>
        <System />
      </StudioProvider>
    </LocaleProvider>,
  );
  fireEvent.click(await screen.findByRole("button", { name: "Check again" }));
  expect(await screen.findByText("Docker could not complete the command.")).toBeVisible();
  localStorage.clear();
});

it.each(["en", "vi"] as const)("wraps the stopped service summary in %s", async (locale) => {
  localStorage.setItem("aegisflow.locale", locale);
  const client = createHarness().client;
  const initial = await client.system();
  if (initial.kind !== "done") throw Error();
  client.system = async () => ({
    kind: "done",
    value: {
      ...initial.value,
      services: initial.value.services.map((s) => (s.id === "timer" ? { ...s, state: "stopped" } : s)),
    },
  });
  render(
    <LocaleProvider>
      <StudioProvider client={client}>
        <System />
      </StudioProvider>
    </LocaleProvider>,
  );
  const summary = locale === "vi" ? "Một số dịch vụ chưa chạy" : "Some services are not running";
  expect(await screen.findByText(locale === "vi" ? "Đã dừng" : "Stopped")).toBeVisible();
  expect(await screen.findByText(summary)).toBeVisible();
  expect(screen.getByText(summary).parentElement).toHaveClass("flex-wrap");
  expect(screen.getByText(summary).parentElement).toHaveClass("[&>span]:whitespace-normal");
  expect(screen.queryByText(locale === "vi" ? "Tất cả đang chạy" : "All running")).not.toBeInTheDocument();
  localStorage.clear();
});

it("uses the mockup stages in the two agent boxes", async () => {
  localStorage.setItem("aegisflow.locale", "en");
  const client = createHarness().client;
  render(
    <LocaleProvider>
      <StudioProvider client={client}>
        <System />
      </StudioProvider>
    </LocaleProvider>,
  );
  expect(await screen.findByText(/Implement ·/)).toBeVisible();
  expect(screen.getByText(/Review ·/)).toBeVisible();
  localStorage.clear();
});

it("shows individual versions when services differ", async () => {
  localStorage.setItem("aegisflow.locale", "en");
  const client = createHarness().client;
  const initial = await client.system();
  if (initial.kind !== "done") throw Error();
  client.system = async () => ({
    kind: "done",
    value: {
      ...initial.value,
      services: initial.value.services.map((s) => (s.id === "api" ? { ...s, version: "2.3.4" } : s)),
    },
  });
  render(
    <LocaleProvider>
      <StudioProvider client={client}>
        <System />
      </StudioProvider>
    </LocaleProvider>,
  );
  expect(await screen.findByText("2.3.4", { exact: false })).toBeVisible();
  localStorage.clear();
});

it("keeps logs available while a service command is pending", async () => {
  localStorage.setItem("aegisflow.locale", "en");
  const client = createHarness().client;
  const initial = await client.system();
  if (initial.kind !== "done") throw Error();
  client.system = async () => ({
    kind: "done",
    value: {
      ...initial.value,
      services: initial.value.services.map((s) =>
        s.id === "worker"
          ? { ...s, pending: { id: "pending", action: "restart", state: "waiting", waitsFor: 2 } }
          : s,
      ),
    },
  });
  client.systemCommand = async () => ({ state: "waiting", code: null });
  render(
    <LocaleProvider>
      <StudioProvider client={client}>
        <System />
      </StudioProvider>
    </LocaleProvider>,
  );
  const worker = (await screen.findByText("Worker")).closest("div")!.parentElement!;
  expect(worker.querySelector("button")).toBeEnabled();
  expect(worker).toHaveTextContent("waits for 2 stages");
  localStorage.clear();
});

it("keeps watching a command that successfully waits longer than two minutes", async () => {
  localStorage.setItem("aegisflow.locale", "en");
  const client = createHarness().client;
  const initial = await client.system();
  if (initial.kind !== "done") throw Error();
  client.system = async () => ({
    kind: "done",
    value: {
      ...initial.value,
      services: initial.value.services.map((s) =>
        s.id === "worker"
          ? { ...s, pending: { id: "waiting-command", action: "restart", state: "waiting", waitsFor: 2 } }
          : s,
      ),
    },
  });
  let reads = 0;
  client.systemCommand = async () => {
    reads++;
    return { state: "waiting", code: null };
  };
  vi.useFakeTimers();
  try {
    render(
      <LocaleProvider>
        <StudioProvider client={client}>
          <System />
        </StudioProvider>
      </LocaleProvider>,
    );
    await act(async () => {
      await vi.advanceTimersByTimeAsync(0);
    });
    await act(async () => {
      await vi.advanceTimersByTimeAsync(130000);
    });
    expect(reads).toBeGreaterThan(24);
    expect(screen.getByText(/waits for 2 stages/)).toBeVisible();
    expect(screen.queryByText(/result is not known/)).not.toBeInTheDocument();
  } finally {
    vi.useRealTimers();
    localStorage.clear();
  }
});

it("shows the failure details and when the manager stopped responding", async () => {
  localStorage.setItem("aegisflow.locale", "vi");
  const client = createHarness().client;
  const initial = await client.system();
  if (initial.kind !== "done") throw Error();
  client.system = async () => ({
    kind: "done",
    value: {
      ...initial.value,
      stale: true,
      checkedAt: "2026-12-29T14:02:00",
      services: initial.value.services.map((s) =>
        s.id === "timer"
          ? { ...s, state: "failed", restarts: 4, lastExit: { at: "2026-12-29T14:01:00", code: 1 } }
          : s,
      ),
    },
  });
  render(
    <LocaleProvider>
      <StudioProvider client={client}>
        <System />
      </StudioProvider>
    </LocaleProvider>,
  );
  expect(await screen.findByText("1 dịch vụ lỗi")).toBeVisible();
  expect(screen.getByText("Tự khởi động lại 4 lần")).toBeVisible();
  expect(screen.getByText(/Dừng lần cuối 14:01/)).toBeVisible();
  expect(screen.getByRole("status")).toHaveTextContent("14:02");
  localStorage.clear();
});

it("explains a host installation without a report", async () => {
  localStorage.setItem("aegisflow.locale", "en");
  const client = createHarness().client;
  const initial = await client.system();
  if (initial.kind !== "done") throw Error();
  client.system = async () => ({
    kind: "done",
    value: { ...initial.value, checkedAt: null, stale: true, install: { kind: "host", canManage: false } },
  });
  render(
    <LocaleProvider>
      <StudioProvider client={client}>
        <System />
      </StudioProvider>
    </LocaleProvider>,
  );
  expect(
    await screen.findByText("This installation runs on the host and cannot be managed here."),
  ).toBeVisible();
  localStorage.clear();
});
it.each([
  ["en", "Docker & system", "You do not have access to this page."],
  ["vi", "Docker & hệ thống", "Bạn không có quyền xem trang này."],
] as const)("shows the title and access reason in %s", async (locale, title, message) => {
  localStorage.setItem("aegisflow.locale", locale);
  const client = createHarness().client;
  client.system = async () => ({ kind: "not_allowed" });
  render(
    <LocaleProvider>
      <StudioProvider client={client}>
        <System />
      </StudioProvider>
    </LocaleProvider>,
  );
  expect(await screen.findByRole("alert")).toHaveTextContent(message);
  expect(screen.getByRole("heading", { name: title })).toBeVisible();
  localStorage.clear();
});

it("hides the previous system view and open dialog when access is revoked", async () => {
  localStorage.setItem("aegisflow.locale", "en");
  const client = createHarness().client;
  render(
    <LocaleProvider>
      <StudioProvider client={client}>
        <System />
      </StudioProvider>
    </LocaleProvider>,
  );
  await screen.findByText("Database");
  fireEvent.click(screen.getByRole("button", { name: "Review and clean" }));
  expect(await screen.findByText("Unused image", { exact: false })).toBeVisible();
  const original = client.system;
  client.system = async () => ({ kind: "not_allowed" });
  fireEvent(document, new Event("visibilitychange"));
  expect(await screen.findByText("You do not have access to this page.")).toBeVisible();
  expect(screen.queryByText("Database")).not.toBeInTheDocument();
  expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  client.system = original;
  fireEvent(document, new Event("visibilitychange"));
  expect(await screen.findByText("Database")).toBeVisible();
  expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  localStorage.clear();
});
