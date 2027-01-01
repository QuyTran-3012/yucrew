import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { WritableScope } from "@/components/async-state";
import { apiError } from "@/lib/api/errors";
import { LocaleProvider, useLocale } from "@/lib/i18n/provider";
import { StudioProvider } from "@/lib/studio-provider";
import { createHarness } from "@/lib/fixture/test-harness";
import { Settings } from "./settings";

function Language() {
  return <output data-testid="locale">{useLocale().locale}</output>;
}
function show(client: ReturnType<typeof createHarness>["client"], writable = true) {
  render(
    <LocaleProvider>
      <StudioProvider client={client}>
        <WritableScope writable={writable}>
          <Settings />
          <Language />
        </WritableScope>
      </StudioProvider>
    </LocaleProvider>,
  );
}
beforeEach(() => localStorage.setItem("aegisflow.locale", "en"));
afterEach(() => localStorage.clear());

it("edits and restores the Manager fix limits", async () => {
  const { client } = createHarness();
  show(client);
  const toggle = await screen.findByRole("switch", { name: "Find the cause and continue" });
  expect(toggle).toHaveAttribute("aria-checked", "true");
  fireEvent.click(screen.getByRole("button", { name: "Edit Manager limits" }));
  fireEvent.change(screen.getByLabelText("Different approaches for one task"), { target: { value: "5" } });
  fireEvent.change(screen.getByLabelText("Fixes for one request"), { target: { value: "30" } });
  fireEvent.click(screen.getByRole("button", { name: "Save" }));
  await waitFor(async () =>
    expect((await client.setting("manager_fix")).value).toEqual({
      enabled: true,
      perTask: 5,
      perRequest: 30,
    }),
  );
  fireEvent.click(screen.getByRole("button", { name: "Restore defaults" }));
  fireEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Restore defaults" }));
  await waitFor(async () =>
    expect((await client.setting("manager_fix")).value).toEqual({
      enabled: true,
      perTask: 3,
      perRequest: 10,
    }),
  );
});

it("turns a feature on and says it is in effect", async () => {
  const { client } = createHarness();
  const change = vi.spyOn(client, "changeSetting");
  show(client);
  const toggle = await screen.findByRole("switch", { name: "Install packages" });
  expect(toggle).toHaveAttribute("aria-checked", "false");
  fireEvent.click(toggle);
  await waitFor(() => expect(toggle).toHaveAttribute("aria-checked", "true"));
  expect(change).toHaveBeenCalledWith(
    expect.objectContaining({ key: "dependencies", value: "on", revision: 0 }),
  );
  expect(screen.getByText("Saved, in effect now.")).toBeInTheDocument();
});

it("does not overwrite a change made elsewhere", async () => {
  const { client } = createHarness();
  show(client);
  const toggle = await screen.findByRole("switch", { name: "Install packages" });
  // Người khác bật từ trước; ở đây vẫn thấy đang tắt nên bấm là muốn bật: đã đúng ý, không gửi nữa.
  const now = await client.setting("knowledge");
  await client.changeSetting({
    key: "knowledge",
    value: "on",
    revision: 0,
    etag: now.etag,
    idempotencyKey: "a",
  });
  await client.changeSetting({
    key: "timezone",
    value: "Asia/Tokyo",
    revision: 0,
    etag: (await client.setting("timezone")).etag,
    idempotencyKey: "b",
  });
  const change = vi.spyOn(client, "changeSetting");
  fireEvent.click(screen.getByRole("button", { name: "Edit language and time zone" }));
  fireEvent.change(screen.getByLabelText("Time zone"), { target: { value: "Asia/Ho_Chi_Minh" } });
  fireEvent.click(screen.getByRole("button", { name: "Save" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("Someone just changed this");
  expect(change).not.toHaveBeenCalled();
  expect(screen.getByText("Asia/Tokyo")).toBeInTheDocument();
  expect(toggle).toHaveAttribute("aria-checked", "false");
});

it("sets the default language without touching a personal choice", async () => {
  const { client } = createHarness();
  show(client);
  fireEvent.click(await screen.findByRole("button", { name: "Edit language and time zone" }));
  fireEvent.change(screen.getByLabelText("Default language"), { target: { value: "vi" } });
  fireEvent.click(screen.getByRole("button", { name: "Save" }));
  await waitFor(() => expect(localStorage.getItem("aegisflow.locale-default")).toBe("vi"));
  expect(screen.getByTestId("locale")).toHaveTextContent("en");
});

it("uses the default language for someone who never chose one", async () => {
  localStorage.clear();
  localStorage.setItem("aegisflow.locale-default", "vi");
  show(createHarness().client);
  expect(await screen.findByRole("heading", { name: "Cài đặt" })).toBeInTheDocument();
});

it("links to the owner diagnostics page", async () => {
  show(createHarness().client);
  expect(await screen.findByRole("link", { name: "Report an error" })).toHaveAttribute(
    "href",
    "/diagnostics",
  );
});

it("asks before restoring defaults and lists what changes", async () => {
  const { client } = createHarness();
  show(client);
  const toggle = await screen.findByRole("switch", { name: "Install packages" });
  expect(screen.queryByRole("button", { name: "Restore defaults" })).toBeNull();
  fireEvent.click(toggle);
  fireEvent.click(await screen.findByRole("button", { name: "Restore defaults" }));
  const dialog = screen.getByRole("dialog");
  expect(
    within(dialog)
      .getAllByRole("listitem")
      .map((item) => item.textContent),
  ).toEqual(["Install packages"]);
  expect(toggle).toHaveAttribute("aria-checked", "true");
  fireEvent.click(within(dialog).getByRole("button", { name: "Restore defaults" }));
  await waitFor(() => expect(toggle).toHaveAttribute("aria-checked", "false"));
});

it("explains why a feature cannot be changed", async () => {
  const { client } = createHarness();
  const original = client.settings.bind(client);
  client.settings = async () => {
    const value = await original();
    const details = value.settingDetails!;
    return {
      ...value,
      settingDetails: {
        ...details,
        knowledge: { ...details.knowledge!, changeable: false, reason: "locked_by_version" },
      },
    };
  };
  show(client);
  expect(await screen.findByRole("switch", { name: "Previews" })).toBeDisabled();
  expect(screen.getByText("Previews are not set up on this machine.")).toBeInTheDocument();
  expect(screen.getByRole("switch", { name: "Add knowledge to prompts" })).toBeDisabled();
  expect(screen.getByRole("link", { name: "Approve a new version" })).toHaveAttribute(
    "href",
    "/workspace/agents",
  );
});

it("says when it is not clear whether a change was saved", async () => {
  const { client } = createHarness();
  client.changeSetting = async () => {
    throw apiError("response_lost");
  };
  show(client);
  fireEvent.click(await screen.findByRole("switch", { name: "Install packages" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("not clear whether this was saved");
});

it("locks every change while the console is read-only", async () => {
  show(createHarness().client, false);
  expect(await screen.findByRole("switch", { name: "Install packages" })).toBeDisabled();
  expect(screen.getByRole("button", { name: "Edit language and time zone" })).toBeDisabled();
});

it("shows the owner-only message for a 404", async () => {
  const { client } = createHarness();
  client.settings = async () => {
    throw apiError("owner_only");
  };
  show(client);
  expect(await screen.findByText("Only the owner can see this page.")).toBeInTheDocument();
});

it("retries a failed settings read", async () => {
  const { client } = createHarness();
  const original = client.settings.bind(client);
  let calls = 0;
  client.settings = async () => {
    if (++calls === 1) throw new Error("failed");
    return original();
  };
  show(client);
  fireEvent.click(await screen.findByRole("button", { name: "Try again" }));
  expect(await screen.findByRole("heading", { name: "Features" })).toBeInTheDocument();
});

it("hides Manager settings when an older server omits them", async () => {
  const { client } = createHarness();
  const settings = client.settings.bind(client);
  client.settings = async () => {
    const value = await settings();
    const details = { ...value.settingDetails };
    delete details.manager_fix;
    return { ...value, settingDetails: details };
  };
  show(client);
  await screen.findByRole("heading", { name: "Features" });
  expect(
    screen.queryByRole("heading", { name: "The Manager fixes errors on its own" }),
  ).not.toBeInTheDocument();
});

it("toggles Manager fixing and rejects limits outside their ranges", async () => {
  const { client } = createHarness();
  const change = vi.spyOn(client, "changeSetting");
  show(client);
  fireEvent.click(await screen.findByRole("switch", { name: "Find the cause and continue" }));
  await waitFor(async () =>
    expect((await client.setting("manager_fix")).value).toEqual({
      enabled: false,
      perTask: 3,
      perRequest: 10,
    }),
  );
  fireEvent.click(screen.getByRole("button", { name: "Edit Manager limits" }));
  const task = screen.getByLabelText("Different approaches for one task");
  const request = screen.getByLabelText("Fixes for one request");
  fireEvent.change(task, { target: { value: "6" } });
  fireEvent.change(request, { target: { value: "31" } });
  expect(task).toBeInvalid();
  expect(request).toBeInvalid();
  fireEvent.click(screen.getByRole("button", { name: "Save" }));
  expect(change).toHaveBeenCalledTimes(1);
});

it("shows Manager settings in Vietnamese", async () => {
  localStorage.setItem("aegisflow.locale", "vi");
  const { client } = createHarness();
  show(client);
  expect(await screen.findByRole("heading", { name: "Manager tự xử lý lỗi" })).toBeVisible();
  expect(screen.getByText("Số cách thử cho một task")).toBeVisible();
  expect(screen.getByText("Số lần xử lý cho một yêu cầu")).toBeVisible();
  expect(screen.getByText("Tắt thì app chỉ chạy lại theo luật cũ rồi chờ bạn.")).toBeVisible();
});

it("asks for the password before turning password sign-in off", async () => {
  const { client } = createHarness();
  show(client);
  fireEvent.click(await screen.findByRole("switch", { name: "Sign in with a password" }));
  const dialog = screen.getByRole("dialog");
  expect(within(dialog).getByLabelText("Password")).toBeVisible();
  expect(within(dialog).getByText(/anybody and any program/i)).toBeVisible();
});

it.each([
  ["invalid_credentials", "Incorrect password"],
  ["login_throttled", "Too many attempts"],
  ["response_lost", "Could not save"],
])("shows a password change failure: %s", async (code, message) => {
  const { client } = createHarness();
  client.changePasswordLogin = async () => {
    throw apiError(code);
  };
  show(client);
  fireEvent.click(await screen.findByRole("switch", { name: "Sign in with a password" }));
  fireEvent.change(screen.getByLabelText("Password"), { target: { value: "wrong" } });
  fireEvent.click(screen.getByRole("button", { name: "Turn off" }));
  expect(await screen.findByRole("alert")).toHaveTextContent(message);
  expect(screen.getByLabelText("Password")).toHaveValue("");
});

it("forgets the typed password when the dialog is dismissed", async () => {
  const { client } = createHarness();
  show(client);
  const toggle = await screen.findByRole("switch", { name: "Sign in with a password" });
  fireEvent.click(toggle);
  fireEvent.change(screen.getByLabelText("Password"), { target: { value: "typed" } });
  fireEvent.keyDown(screen.getByLabelText("Password"), { key: "Escape" });
  await waitFor(() => expect(screen.queryByLabelText("Password")).toBeNull());
  fireEvent.click(toggle);
  expect(screen.getByLabelText("Password")).toHaveValue("");
});

it("turns password sign-in off and back on", async () => {
  const { client } = createHarness();
  show(client);
  const toggle = await screen.findByRole("switch", { name: "Sign in with a password" });
  fireEvent.click(toggle);
  fireEvent.change(screen.getByLabelText("Password"), { target: { value: "value" } });
  fireEvent.click(screen.getByRole("button", { name: "Turn off" }));
  await waitFor(() => expect(toggle).toHaveAttribute("aria-checked", "false"));
  fireEvent.click(toggle);
  await waitFor(() => expect(toggle).toHaveAttribute("aria-checked", "true"));
});

it("shows loading and saving while password settings are pending", async () => {
  const { client } = createHarness();
  const original = client.passwordLogin.bind(client);
  let finishLoad!: (value: Awaited<ReturnType<typeof original>>) => void;
  client.passwordLogin = () =>
    new Promise((resolve) => {
      finishLoad = resolve;
    });
  let finishSave!: () => void;
  client.changePasswordLogin = () =>
    new Promise((resolve) => {
      finishSave = resolve;
    });
  show(client);
  expect(await screen.findByText("Loading…")).toBeVisible();
  await waitFor(() => expect(finishLoad).toBeTypeOf("function"));
  finishLoad(await original());
  fireEvent.click(await screen.findByRole("switch", { name: "Sign in with a password" }));
  fireEvent.change(screen.getByLabelText("Password"), { target: { value: "value" } });
  fireEvent.click(screen.getByRole("button", { name: "Turn off" }));
  expect(screen.getByRole("button", { name: "Saving…" })).toBeDisabled();
  finishSave();
});

it("shows password controls in Vietnamese", async () => {
  localStorage.setItem("aegisflow.locale", "vi");
  show(createHarness().client);
  fireEvent.click(await screen.findByRole("switch", { name: "Đăng nhập bằng mật khẩu" }));
  expect(screen.getByLabelText("Mật khẩu")).toBeVisible();
  expect(screen.getByText(/Bất kỳ ai và chương trình nào/)).toBeVisible();
});

it("retries a failed password setting read", async () => {
  const { client } = createHarness();
  const original = client.passwordLogin.bind(client);
  client.passwordLogin = vi.fn().mockRejectedValueOnce(new Error("offline")).mockImplementation(original);
  show(client);
  fireEvent.click(await screen.findByRole("button", { name: "Could not load. Try again" }));
  expect(await screen.findByRole("switch", { name: "Sign in with a password" })).toBeEnabled();
});

it("shows repository graph settings and changes the switch", async () => {
  const { client } = createHarness();
  show(client);
  expect(await screen.findByRole("heading", { name: "Code graph" })).toBeInTheDocument();
  const switches = await screen.findAllByRole("switch", { name: /use code graph .+/i });
  const toggle = switches[0];
  const before = toggle.getAttribute("aria-checked");
  fireEvent.click(toggle);
  await waitFor(() => expect(toggle.getAttribute("aria-checked")).not.toBe(before));
});

it("shows graph prompt settings in Vietnamese", async () => {
  localStorage.setItem("aegisflow.locale", "vi");
  const { client } = createHarness();
  const settings = client.settings.bind(client);
  vi.spyOn(client, "settings").mockImplementation(async () => {
    const data = await settings();
    const sample = data.settingDetails!["language"];
    return {
      ...data,
      settingDetails: {
        ...data.settingDetails,
        code_map_prompt: { ...sample, value: "on" },
        code_map_prompt_tokens: { ...sample, value: 1200 },
      },
    };
  });
  show(client);
  expect(await screen.findByRole("switch", { name: "Đưa bản đồ vào prompt" })).toHaveAttribute(
    "aria-checked",
    "true",
  );
  expect(screen.getByText("Giới hạn token của bản đồ").parentElement).toHaveTextContent(
    "Giới hạn token của bản đồ: 1.200",
  );
  expect(await screen.findAllByRole("switch", { name: /Dùng bản đồ mã .+/ })).not.toHaveLength(0);
});

it.each([
  [
    "en",
    /Use code graph Notes \/ notes/,
    "Result unknown. Check again using the same command key.",
    "Check again with the same key",
  ],
  [
    "vi",
    /Dùng bản đồ mã Notes \/ notes/,
    "Chưa rõ kết quả. Hãy kiểm tra lại bằng cùng khóa lệnh.",
    "Kiểm tra lại bằng cùng khóa",
  ],
] as const)("reconciles a graph toggle and restores focus in %s", async (locale, name, message, retry) => {
  localStorage.setItem("aegisflow.locale", locale);
  const h = createHarness();
  const command = vi.spyOn(h.client, "codeMapCommand");
  show(h.client);
  const toggle = await screen.findByRole("switch", { name });
  h.dropNextResponse();
  fireEvent.click(toggle);
  expect(await screen.findByText(message)).toBeInTheDocument();
  const retryButton = screen.getByRole("button", { name: retry });
  await waitFor(() => expect(retryButton).toHaveFocus());
  fireEvent.click(retryButton);
  await waitFor(() => expect(toggle).toHaveAttribute("aria-checked", "false"));
  expect(command.mock.calls[1][0]).toEqual(command.mock.calls[0][0]);
  await waitFor(() => expect(toggle).toHaveFocus());
  fireEvent.click(toggle);
  await waitFor(() => expect(toggle).toHaveAttribute("aria-checked", "true"));
});

it.each([
  ["en", /Use code graph Notes \/ notes/, "Only the owner can change this setting."],
  ["vi", /Dùng bản đồ mã Notes \/ notes/, "Chỉ chủ sở hữu có thể thay đổi cài đặt này."],
] as const)("explains a refused graph toggle and locks it offline in %s", async (locale, name, refusal) => {
  localStorage.setItem("aegisflow.locale", locale);
  const h = createHarness();
  vi.spyOn(h.client, "codeMapCommand").mockResolvedValue({ kind: "blocked", reasons: ["owner_required"] });
  show(h.client);
  const toggle = await screen.findByRole("switch", { name });
  await waitFor(() => expect(toggle).toBeEnabled());
  fireEvent.click(toggle);
  expect(await screen.findByText(refusal)).toBeInTheDocument();
  fireEvent(window, new Event("offline"));
  await waitFor(() => expect(toggle).toBeDisabled());
  fireEvent(window, new Event("online"));
});

it("loads every page of a long repository list with bounded concurrent reads", async () => {
  const h = createHarness();
  const binding = (await h.client.listRepositories(h.projectId)).items[0];
  const view = await h.client.getRepositoryView(h.projectId, binding.repository_id);
  vi.spyOn(h.client, "listRepositories").mockImplementation(async (_project, cursor) => ({
    items: Array.from({ length: cursor ? 5 : 12 }, (_, i) => ({
      ...binding,
      repository_id: `test-${cursor ? 12 + i : i}`,
    })),
    ...(cursor ? {} : { nextCursor: "next" }),
  }));
  let active = 0;
  let peak = 0;
  vi.spyOn(h.client, "getRepositoryView").mockImplementation(async (_project, id) => {
    active++;
    peak = Math.max(peak, active);
    await Promise.resolve();
    active--;
    return { ...view, data: { ...view.data, repository_id: id, url: `https://example.com/org/${id}` } };
  });
  show(h.client);
  await waitFor(() =>
    expect(screen.getAllByRole("switch", { name: /Use code graph Notes \/ test-/ })).toHaveLength(17),
  );
  expect(peak).toBeLessThanOrEqual(8);
  expect(h.client.listRepositories).toHaveBeenCalledWith(h.projectId, "next");
});

it("retries a failed graph list without enabling stale controls", async () => {
  const h = createHarness();
  const list = h.client.listRepositories.bind(h.client);
  vi.spyOn(h.client, "listRepositories")
    .mockRejectedValueOnce(new Error("unavailable"))
    .mockImplementation(list);
  show(h.client);
  expect(await screen.findByText("Could not load repository maps.")).toBeInTheDocument();
  fireEvent.click(within(screen.getByRole("alert")).getByRole("button", { name: "Try again" }));
  expect(await screen.findByRole("switch", { name: /Use code graph Notes \/ notes/ })).toBeEnabled();
});

it.each([
  ["en", "Under 30 code files: impact is checked, but the map is not added to prompts."],
  ["vi", "Dưới 30 file mã: vẫn kiểm ảnh hưởng, nhưng không đưa bản đồ vào prompt."],
] as const)("explains a small graph in settings in %s", async (locale, note) => {
  localStorage.setItem("aegisflow.locale", locale);
  const h = createHarness();
  const view = h.client.getRepositoryView.bind(h.client);
  vi.spyOn(h.client, "getRepositoryView").mockImplementation(async (...args) => {
    const result = await view(...args);
    return { ...result, codeMap: { ...result.codeMap, codeFiles: 24 } };
  });
  show(h.client);
  expect(await screen.findByText(note)).toBeInTheDocument();
});

it("refreshes another project's graph when it changes", async () => {
  const h = createHarness({ allProjects: true });
  show(h.client);
  const toggle = await screen.findByRole("switch", { name: /Use code graph Agent Kit \/ agent-kit/ });
  expect(toggle).toHaveAttribute("aria-checked", "true");
  const other = h.secondTab();
  const view = await other.getRepositoryView(h.foreignProjectId, "repository-2");
  expect(
    (
      await other.codeMapCommand({
        projectId: h.foreignProjectId,
        repositoryId: "repository-2",
        revision: view.data.revision,
        etag: view.etag,
        idempotencyKey: "other-tab",
        enabled: false,
      })
    ).kind,
  ).toBe("recorded");
  await waitFor(() => expect(toggle).toHaveAttribute("aria-checked", "false"));
});

it("shows a pending graph command and blocks another click", async () => {
  const h = createHarness();
  const original = h.client.codeMapCommand.bind(h.client);
  let release: (() => void) | undefined;
  const gate = new Promise<void>((resolve) => {
    release = resolve;
  });
  const command = vi.spyOn(h.client, "codeMapCommand").mockImplementation(async (input) => {
    await gate;
    return original(input);
  });
  show(h.client);
  const toggle = await screen.findByRole("switch", { name: /Use code graph Notes \/ notes/ });
  await waitFor(() => expect(toggle).toBeEnabled());
  fireEvent.click(toggle);
  expect(await screen.findByText("Sending command…")).toBeInTheDocument();
  expect(toggle).toBeDisabled();
  fireEvent.click(toggle);
  expect(command).toHaveBeenCalledTimes(1);
  release?.();
  await waitFor(() => expect(toggle).toHaveAttribute("aria-checked", "false"));
});

it("allows graph changes when the selected project has no requests", async () => {
  const h = createHarness();
  const snapshot = h.client.snapshot.bind(h.client);
  vi.spyOn(h.client, "snapshot").mockImplementation(async (project) => ({
    ...(await snapshot(project)),
    requests: [],
  }));
  show(h.client);
  const toggle = await screen.findByRole("switch", { name: /Use code graph Notes \/ notes/ });
  await waitFor(() => expect(toggle).toBeEnabled());
  fireEvent.click(toggle);
  await waitFor(() => expect(toggle).toHaveAttribute("aria-checked", "false"));
});

it.each([
  [
    "en",
    "Add the map to prompts",
    "Edit code graph token limit",
    "Code graph token limit",
    "Save",
    "Restore defaults",
  ],
  [
    "vi",
    "Đưa bản đồ vào prompt",
    "Sửa giới hạn token bản đồ",
    "Giới hạn token của bản đồ",
    "Lưu",
    "Về mặc định",
  ],
] as const)(
  "edits and resets graph prompt settings in %s",
  async (locale, name, edit, limit, save, reset) => {
    localStorage.setItem("aegisflow.locale", locale);
    const { client } = createHarness();
    show(client);
    const toggle = await screen.findByRole("switch", { name });
    fireEvent.click(toggle);
    await waitFor(() => expect(toggle).toHaveAttribute("aria-checked", "true"));
    fireEvent.click(screen.getByRole("button", { name: edit }));
    fireEvent.change(within(screen.getByRole("dialog")).getByLabelText(limit), { target: { value: "300" } });
    fireEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name: save }));
    await waitFor(async () => expect((await client.setting("code_map_prompt_tokens")).value).toBe(300));
    fireEvent.click(screen.getByRole("button", { name: reset }));
    fireEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name: reset }));
    await waitFor(async () => expect((await client.setting("code_map_prompt_tokens")).value).toBe(1500));
    expect((await client.setting("code_map_prompt")).value).toBe("off");
  },
);

it.each([
  ["en", "Add the map to prompts", "Edit code graph token limit"],
  ["vi", "Đưa bản đồ vào prompt", "Sửa giới hạn token bản đồ"],
] as const)("disables graph settings when not writable in %s", async (locale, name, edit) => {
  localStorage.setItem("aegisflow.locale", locale);
  const { client } = createHarness();
  show(client, false);
  expect(await screen.findByRole("switch", { name })).toBeDisabled();
  expect(screen.getByRole("button", { name: edit })).toBeDisabled();
});

it("restores focus after editing the graph limit", async () => {
  const { client } = createHarness();
  show(client);
  const button = await screen.findByRole("button", { name: "Edit code graph token limit" });
  button.focus();
  fireEvent.click(button);
  fireEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Cancel" }));
  await waitFor(() => expect(button).toHaveFocus());
});

it("reports an uncertain graph setting result and reloads it", async () => {
  const { client } = createHarness();
  vi.spyOn(client, "changeSetting").mockRejectedValueOnce(new Error("lost"));
  show(client);
  fireEvent.click(await screen.findByRole("switch", { name: "Add the map to prompts" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("not clear whether this was saved");
  expect(screen.getByRole("switch", { name: "Add the map to prompts" })).toHaveAttribute(
    "aria-checked",
    "false",
  );
});

it("does not overwrite a graph limit changed elsewhere", async () => {
  const { client } = createHarness();
  show(client);
  fireEvent.click(await screen.findByRole("button", { name: "Edit code graph token limit" }));
  const setting = await client.setting("code_map_prompt_tokens");
  await client.changeSetting({
    key: "code_map_prompt_tokens",
    value: 200,
    revision: setting.revision,
    etag: setting.etag,
    idempotencyKey: "other-owner",
  });
  fireEvent.change(within(screen.getByRole("dialog")).getByRole("spinbutton"), { target: { value: "300" } });
  fireEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Save" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("Someone just changed this");
  expect((await client.setting("code_map_prompt_tokens")).value).toBe(200);
});
