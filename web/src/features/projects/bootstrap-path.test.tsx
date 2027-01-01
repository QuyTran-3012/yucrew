import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { act, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { createHarness } from "@/lib/fixture/test-harness";
import { LocaleProvider } from "@/lib/i18n/provider";
import { StudioProvider } from "@/lib/studio-provider";
import type { BootstrapIntent } from "@/lib/studio-client";
import { BootstrapStatus } from "./bootstrap-status";
import { refusalMessages } from "./link-messages";

const backend = (file: string) =>
  readFileSync(resolve(process.cwd(), "../backend/aegisflow/api", file), "utf8");
const part = (file: string, from: string, to: string) => {
  const source = backend(file);
  const start = source.indexOf(from);
  const end = source.indexOf(to, start);
  if (start < 0 || end < 0) throw new Error(`missing ${from} in ${file}`);
  return source.slice(start, end);
};
/** Mã từ chối đọc thẳng từ mã nguồn backend của ba route. */
function refusalCodes(): string[] {
  const sources = [
    backend("bootstrap_link.py"),
    part("repositories.py", "def _register(", "router = APIRouter()"),
    part("requests.py", "def repository_reason(", "def _next_key("),
    part("requests.py", "def insert_request(", "router = APIRouter()"),
    part("bootstrap.py", "def owner(", "def select_template("),
    part("commands.py", "def run_command(", "router = APIRouter()"),
  ].join("\n");
  const found = [
    ...sources.matchAll(/(?:Blocked\(\(|Conflict\()\s*"([a-z_]+)"/g),
    ...sources.matchAll(/ApiError\(\s*\d+,\s*"([a-z_]+)"/g),
    ...sources.matchAll(/return "((?:repository|clone|read)_[a-z_]+)"/g),
  ].map((match) => match[1]);
  // missing() trả 404; registry.resolve trả hai mã này; lỗi kiểm body là invalid_request.
  return [...new Set([...found, "not_found", "unknown_workflow", "missing_ui_task", "invalid_request"])];
}

const base: BootstrapIntent = {
  id: "a",
  status: "done",
  target: { owner: "example", name: "demo", branch: "main", visibility: "private" },
  operations: [
    { code: "create_repository", status: "confirmed" },
    { code: "create_seed", status: "confirmed" },
  ],
  stopCode: null,
  repositoryUrl: "https://github.com/example/demo",
  seedCommit: "a".repeat(40),
  projectId: null,
  requestId: null,
  repository: "none",
  baseMatchesSeed: null,
};
const linked = (value: Partial<BootstrapIntent>) => ({ ...base, projectId: "p1", ...value });

type Harness = ReturnType<typeof createHarness>;
let h: Harness;
function repository(status: string) {
  vi.spyOn(h.client, "listRepositories").mockResolvedValue({
    items: [{ repository_id: "r1", status, revision: 3 }],
  } as never);
  vi.spyOn(h.client, "getRepositoryView").mockResolvedValue({
    data: { repository_id: "r1", status, revision: 3 },
    etag: '"e3"',
  } as never);
}
async function settle(ms = 0) {
  await act(async () => {
    await vi.advanceTimersByTimeAsync(ms);
  });
}
async function mount(intent: BootstrapIntent) {
  const read = vi.spyOn(h.client, "bootstrapIntent").mockResolvedValue(intent);
  const view = render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <BootstrapStatus id="a" onStart={() => {}} />
      </StudioProvider>
    </LocaleProvider>,
  );
  await settle();
  return { read, view };
}
const steps = () => within(screen.getByRole("list", { name: /Path|Các bước/ })).getAllByRole("listitem");
const states = () => steps().map((item) => item.getAttribute("data-state"));
const primary = () =>
  Array.from(document.querySelectorAll("button[data-primary]")).map((button) => button.textContent);
async function press(name: string | RegExp) {
  fireEvent.click(screen.getByRole("button", { name }));
  await settle();
}

beforeEach(() => {
  vi.useFakeTimers();
  h = createHarness();
  localStorage.clear();
  vi.spyOn(h.client, "listRepositoryProfiles").mockResolvedValue(["default"]);
});
afterEach(() => {
  vi.useRealTimers();
  vi.restoreAllMocks();
});

describe("states of the path", () => {
  it("shows five ordered steps and waits while the repository is being made", async () => {
    await mount({
      ...base,
      status: "active",
      operations: [
        { code: "create_repository", status: "confirmed" },
        { code: "create_seed", status: "intended" },
      ],
    });
    expect(states()).toEqual(["done", "running", "waiting", "waiting", "waiting"]);
    expect(primary()).toEqual([]);
    for (const [index, label] of [
      [0, "Completed"],
      [1, "In progress"],
      [2, "Waiting"],
    ] as const) {
      expect(within(steps()[index]).getByText(label)).toBeVisible();
      expect(steps()[index].querySelector("svg[aria-hidden='true']")).not.toBeNull();
    }
  });

  it("gives running, done and stopped badges different icons", async () => {
    const icons = [];
    for (const status of ["agreed", "active", "done", "stopped"] as const) {
      h = createHarness();
      vi.spyOn(h.client, "listRepositoryProfiles").mockResolvedValue([]);
      const { view } = await mount({ ...base, status });
      icons.push(view.getByTestId("intent-status").querySelector("svg")!.getAttribute("class"));
      view.unmount();
    }
    expect(new Set(icons).size).toBe(4);
  });

  it("offers only creating the project once the repository exists", async () => {
    await mount(base);
    expect(states()).toEqual(["done", "done", "attention", "waiting", "waiting"]);
    expect(primary()).toEqual(["Create the project"]);
    expect(screen.getByRole("textbox", { name: "Project name" })).toHaveValue("demo");
  });

  it("offers connecting with a profile, or says how to grant one", async () => {
    const connect = vi.spyOn(h.client, "bootstrapRepository").mockResolvedValue({ repositoryId: "r1" });
    await mount(linked({}));
    expect(states()).toEqual(["done", "done", "done", "attention", "waiting"]);
    await press("Connect the repository");
    expect(connect).toHaveBeenCalledWith("p1", { profileRef: "default" }, expect.any(String));
  });

  it("offers the token form instead of server commands without a profile", async () => {
    const profiles = vi.spyOn(h.client, "listRepositoryProfiles").mockResolvedValue([]);
    await mount(linked({}));
    expect(screen.getByText(/Enter a GitHub token below/)).toBeVisible();
    expect(screen.getByLabelText("GitHub token")).toHaveAttribute("type", "password");
    expect(primary()).toEqual([]);
    profiles.mockResolvedValue(["default"]);
    await press("Check again");
    expect(primary()).toEqual(["Connect the repository"]);
  });

  it.each(["checking", "cloning", "syncing"])("keeps polling while the repository is %s", async (status) => {
    repository(status);
    const { read } = await mount(linked({ repository: "checking" }));
    expect(states()[3]).toBe("running");
    expect(primary()).toEqual([]);
    expect(vi.getTimerCount()).toBe(1);
    await settle(3000);
    expect(read).toHaveBeenCalledTimes(2);
    expect(vi.getTimerCount()).toBe(1);
  });

  it.each([
    ["registered", "Clone the repository", "clone"],
    ["permission_denied", "Check access again", "check-access"],
    ["clone_failed", "Try cloning again", "clone"],
    ["sync_failed", "Try syncing again", "sync"],
    ["disabled", "Enable the repository", "enable"],
  ])("stops polling at %s and runs the next command", async (status, label, action) => {
    repository(status);
    const command = vi
      .spyOn(h.client, "repositoryCommand")
      .mockResolvedValue({ kind: "pending", statusUrl: "/x" });
    const { read } = await mount(linked({ repository: status === "registered" ? "checking" : "failed" }));
    expect(states()[3]).toBe("attention");
    expect(primary()).toEqual([label]);
    expect(vi.getTimerCount()).toBe(0);
    await settle(60000);
    expect(read).toHaveBeenCalledTimes(1);
    await press(label);
    expect(command).toHaveBeenCalledWith({
      projectId: "p1",
      repositoryId: "r1",
      action,
      revision: 3,
      etag: '"e3"',
      idempotencyKey: expect.any(String),
    });
    expect(read).toHaveBeenCalledTimes(2);
  });

  it("explains an archived connection without offering a command", async () => {
    repository("archived");
    await mount(linked({ repository: "failed" }));
    expect(screen.getByText(/archived/)).toBeVisible();
    expect(primary()).toEqual([]);
  });

  it("opens the first request and then links to it", async () => {
    const scaffold = vi
      .spyOn(h.client, "bootstrapScaffold")
      .mockResolvedValue({ requestId: "q1", key: "REQ-001" });
    const real = h.client.snapshot.bind(h.client);
    vi.spyOn(h.client, "snapshot").mockImplementation(async (project) =>
      project === "p1"
        ? ({ requests: [{ data: { request_id: "q1", key: "REQ-001" } }] } as never)
        : real(project),
    );
    const { read } = await mount(linked({ repository: "ready", baseMatchesSeed: true }));
    expect(states()).toEqual(["done", "done", "done", "done", "attention"]);
    expect(screen.getByText(/nothing is written before you approve/i)).toBeVisible();
    read.mockResolvedValue(linked({ repository: "ready", baseMatchesSeed: true, requestId: "q1" }));
    await press("Open the first request");
    expect(scaffold).toHaveBeenCalledWith("p1", { designChoice: "auto" }, expect.any(String));
    expect(states()[4]).toBe("done");
    expect(screen.getByRole("link", { name: /REQ-001/ })).toHaveAttribute(
      "href",
      "/requests/REQ-001?project=p1",
    );
    expect(primary()).toEqual([]);
    // jsdom hẹn giờ selectionchange khi chuyển tiêu điểm; chạy nốt rồi mới đếm.
    await settle(100);
    expect(vi.getTimerCount()).toBe(0);
  });

  it.each(["en", "vi"] as const)("offers the quick path in %s", async (locale) => {
    localStorage.setItem("aegisflow.locale", locale);
    const scaffold = vi
      .spyOn(h.client, "bootstrapScaffold")
      .mockResolvedValue({ requestId: "q1", key: "REQ-001" });
    await mount(linked({ repository: "ready", baseMatchesSeed: true }));
    const choices = screen.getAllByRole("radio");
    expect(choices[0]).toBeChecked();
    expect(screen.getByText(locale === "vi" ? /AI thiết kế và rà/ : /AI designs and reviews/)).toBeVisible();
    fireEvent.click(choices[1]);
    await press(locale === "vi" ? "Mở request đầu tiên" : "Open the first request");
    expect(scaffold).toHaveBeenCalledWith("p1", { designChoice: "skip" }, expect.any(String));
  });

  it("keeps the uncertain command's key bound to its design choice", async () => {
    const scaffold = vi.spyOn(h.client, "bootstrapScaffold").mockRejectedValue(new Error("response_lost"));
    await mount(linked({ repository: "ready", baseMatchesSeed: true }));
    await press("Open the first request");
    fireEvent.click(screen.getAllByRole("radio")[1]);
    await press("Open the first request");
    fireEvent.click(screen.getAllByRole("radio")[0]);
    await press("Open the first request");
    const calls = scaffold.mock.calls;
    expect(calls[0][1]).toEqual({ designChoice: "auto" });
    expect(calls[1][1]).toEqual({ designChoice: "skip" });
    expect(calls[0][2]).not.toBe(calls[1][2]);
    expect(calls[2][2]).toBe(calls[0][2]);
  });

  it("explains a moved base and offers no dead button", async () => {
    await mount(linked({ repository: "ready", baseMatchesSeed: false }));
    expect(states()[4]).toBe("attention");
    expect(screen.getByText(/main branch has changed/i)).toBeVisible();
    expect(screen.queryByRole("button", { name: "Open the first request" })).toBeNull();
    expect(primary()).toEqual([]);
  });

  it("continues from the server state after a reload", async () => {
    repository("registered");
    const first = await mount(linked({ repository: "checking" }));
    first.view.unmount();
    await mount(linked({ repository: "checking" }));
    expect(states()).toEqual(["done", "done", "done", "attention", "waiting"]);
    expect(primary()).toEqual(["Clone the repository"]);
  });
});

describe("commands", () => {
  it("reuses the key after a lost answer", async () => {
    const create = vi
      .spyOn(h.client, "bootstrapProject")
      .mockRejectedValueOnce(new Error("response_lost"))
      .mockResolvedValue({ projectId: "p1" });
    const { read } = await mount(base);
    await press("Create the project");
    expect(screen.getByRole("alert")).toHaveTextContent(/answer was lost/i);
    read.mockResolvedValue(linked({}));
    await press("Create the project");
    expect(create.mock.calls.map((call) => call[2])).toEqual([
      create.mock.calls[0][2],
      create.mock.calls[0][2],
    ]);
    expect(create.mock.calls[0][2]).toMatch(/^[0-9a-f-]{36}$/);
    expect(states()[2]).toBe("done");
  });

  it("moves focus to the next step after an action", async () => {
    vi.spyOn(h.client, "bootstrapProject").mockResolvedValue({ projectId: "p1" });
    const { read } = await mount(base);
    read.mockResolvedValue(linked({}));
    await press("Create the project");
    expect(document.activeElement).toBe(steps()[3]);
  });

  it("sends one command for two quick presses", async () => {
    const create = vi.spyOn(h.client, "bootstrapProject").mockReturnValue(new Promise(() => {}));
    await mount(base);
    await press("Create the project");
    await press("Create the project");
    expect(create).toHaveBeenCalledTimes(1);
  });

  it("has a sentence in both languages for every backend refusal", () => {
    const codes = refusalCodes();
    expect(codes).toEqual(
      expect.arrayContaining(["already_linked", "base_moved", "read_required", "already_started"]),
    );
    for (const locale of ["en", "vi"] as const)
      expect(codes.filter((code) => !(code in refusalMessages[locale]))).toEqual([]);
  });

  it.each([...refusalCodes().filter((code) => code !== "unauthorized"), "something_new"])(
    "shows the sentence for %s",
    async (code) => {
      vi.spyOn(h.client, "bootstrapProject").mockRejectedValue(new Error(code));
      await mount(base);
      await press("Create the project");
      const messages = refusalMessages.en as Record<string, string>;
      expect(screen.getByRole("alert")).toHaveTextContent(messages[code] ?? messages.general);
    },
  );

  it("speaks Vietnamese", async () => {
    localStorage.setItem("aegisflow.locale", "vi");
    vi.spyOn(h.client, "bootstrapProject").mockRejectedValue(new Error("already_linked"));
    await mount(base);
    await settle();
    expect(within(steps()[2]).getByText("Cần chú ý")).toBeVisible();
    await press("Tạo dự án");
    expect(screen.getByRole("alert")).toHaveTextContent(refusalMessages.vi.already_linked);
  });
});
