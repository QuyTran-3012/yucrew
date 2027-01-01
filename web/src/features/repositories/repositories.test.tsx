vi.mock("next/navigation", () => ({ useRouter: () => ({ push: vi.fn() }) }));
import { act, fireEvent, render, screen, within, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, it, vi } from "vitest";
import { StudioProvider } from "@/lib/studio-provider";
import { LocaleProvider } from "@/lib/i18n/provider";
import { createHarness } from "@/lib/fixture/test-harness";
import { RepositoryList } from "./repository-list";
import { RepositoryDetail } from "./repository-detail";
import { OperationLog } from "./operation-log";
import { load } from "@/lib/fixture/storage";
import { codeGraphSamples } from "@/lib/fixture/code-graph-samples";
import { formatDateTime } from "@/lib/format";

it("offers code graph controls on the repository page", async () => {
  localStorage.setItem("aegisflow.locale", "en");
  const h = createHarness();
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <RepositoryDetail id="repository-1" projectId={h.projectId} />
      </StudioProvider>
    </LocaleProvider>,
  );
  expect(await screen.findByRole("heading", { name: "Code graph" })).toBeInTheDocument();
  expect(screen.getByRole("switch", { name: "Use code graph" })).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Rebuild" })).toBeInTheDocument();
  localStorage.clear();
});

it.each([
  ["en", "ready", "Up to date"],
  ["en", "building", "Building"],
  ["en", "queued", "Queued"],
  ["en", "failed", "Build failed"],
  ["en", "off", "Off"],
  ["en", "none", "Not built yet"],
  ["vi", "ready", "Mới nhất"],
  ["vi", "building", "Đang dựng"],
  ["vi", "queued", "Đang chờ"],
  ["vi", "failed", "Dựng thất bại"],
  ["vi", "off", "Đã tắt"],
  ["vi", "none", "Chưa dựng"],
] as const)("shows the code map state and hides facts when off in %s", async (locale, state, label) => {
  localStorage.setItem("aegisflow.locale", locale);
  const h = createHarness();
  const getView = h.client.getRepositoryView.bind(h.client);
  vi.spyOn(h.client, "getRepositoryView").mockImplementation(async (...args) => {
    const view = await getView(...args);
    return {
      ...view,
      data: { ...view.data, remote_sha: "abcdef012345" },
      codeMap: {
        state,
        commit: "abcdef012345",
        age: 42,
        codeFiles: 3,
        filesLeftOut: 0,
        errorCode: "graph_missing",
      },
    };
  });
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <RepositoryDetail id="repository-1" projectId={h.projectId} />
      </StudioProvider>
    </LocaleProvider>,
  );
  const graph = (await screen.findByRole("heading", { name: locale === "en" ? "Code graph" : "Bản đồ mã" }))
    .parentElement!.parentElement!.parentElement!;
  expect(within(graph).getByText(label, { selector: "span" })).toBeInTheDocument();
  if (state !== "off") {
    expect(graph).toHaveTextContent("abcdef0");
    expect(graph).toHaveTextContent("3");
  } else {
    expect(graph).not.toHaveTextContent("abcdef0");
  }
  if (state === "failed")
    expect(graph).toHaveTextContent(locale === "en" ? "The graph file is missing." : "Tệp bản đồ không còn.");
  localStorage.clear();
});

it.each([
  ["en", "Behind the main branch"],
  ["vi", "Cũ hơn nhánh chính"],
] as const)("shows a behind graph in %s", async (locale, label) => {
  localStorage.setItem("aegisflow.locale", locale);
  const h = createHarness();
  const getView = h.client.getRepositoryView.bind(h.client);
  vi.spyOn(h.client, "getRepositoryView").mockImplementation(async (...args) => {
    const view = await getView(...args);
    return {
      ...view,
      codeMap: {
        ...view.codeMap,
        state: "ready",
        commit: "oldcommit",
        behind: true,
        codeFiles: 50,
        filesLeftOut: 2,
      },
    };
  });
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <RepositoryDetail id="repository-1" projectId={h.projectId} />
      </StudioProvider>
    </LocaleProvider>,
  );
  expect(await screen.findByText(label)).toBeInTheDocument();
  expect(screen.getByText("2")).toBeInTheDocument();
  localStorage.clear();
});

it.each([
  ["en", "current", "Up to date"],
  ["en", "building", "Building"],
  ["en", "behind", "Behind the main branch"],
  ["en", "failed", "Build failed"],
  ["en", "off", "Off"],
  ["en", "small", "Up to date"],
  ["vi", "current", "Mới nhất"],
  ["vi", "building", "Đang dựng"],
  ["vi", "behind", "Cũ hơn nhánh chính"],
  ["vi", "failed", "Dựng thất bại"],
  ["vi", "off", "Đã tắt"],
  ["vi", "small", "Mới nhất"],
] as const)("renders fixture %s %s", async (locale, sample, label) => {
  localStorage.setItem("aegisflow.locale", locale);
  const h = createHarness();
  const { data } = load({ getItem: () => null, setItem: () => {} });
  data.repositories.repositories[0].codeMap = { ...codeGraphSamples[sample] };
  h.setRaw(JSON.stringify(data));
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <RepositoryDetail id="repository-1" projectId={h.projectId} />
      </StudioProvider>
    </LocaleProvider>,
  );
  const title = await screen.findByRole("heading", { name: locale === "en" ? "Code graph" : "Bản đồ mã" });
  const graph = title.parentElement!.parentElement!.parentElement!;
  expect(within(graph).getByText(label, { selector: "span" })).toBeInTheDocument();
  if (sample === "current" || sample === "behind" || sample === "small") {
    expect(graph).toHaveTextContent(
      formatDateTime(
        codeGraphSamples[sample].builtAt!,
        locale,
        Intl.DateTimeFormat().resolvedOptions().timeZone,
      ),
    );
  }
  if (sample === "current") expect(graph).toHaveTextContent("2");
  if (sample === "small")
    expect(graph).toHaveTextContent(locale === "en" ? "fewer than 30 code files" : "dưới 30 file mã");
  if (sample === "failed")
    expect(graph).toHaveTextContent(locale === "en" ? "The build ran out of time." : "Quá thời gian dựng.");
  localStorage.clear();
});

it.each(["en", "vi"] as const)("shows an unknown graph error code in %s", async (locale) => {
  localStorage.setItem("aegisflow.locale", locale);
  const h = createHarness();
  const { data } = load({ getItem: () => null, setItem: () => {} });
  data.repositories.repositories[0].codeMap = {
    ...codeGraphSamples.failed,
    errorCode: "unrecognized_graph_error",
  };
  h.setRaw(JSON.stringify(data));
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <RepositoryDetail id="repository-1" projectId={h.projectId} />
      </StudioProvider>
    </LocaleProvider>,
  );
  expect(await screen.findByText("unrecognized_graph_error")).toBeInTheDocument();
  localStorage.clear();
});

it("locks graph controls for a read-only project", async () => {
  const h = createHarness();
  const getView = h.client.getRepositoryView.bind(h.client);
  vi.spyOn(h.client, "getRepositoryView").mockImplementation(async (...args) => ({
    ...(await getView(...args)),
    canWrite: false,
  }));
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <RepositoryDetail id="repository-1" projectId={h.projectId} />
      </StudioProvider>
    </LocaleProvider>,
  );
  expect(await screen.findByRole("switch", { name: "Use code graph" })).toBeDisabled();
  expect(screen.getByRole("button", { name: "Rebuild" })).toBeDisabled();
});

it.each([
  ["building", "Building"],
  ["behind", "Behind the main branch"],
] as const)("refreshes a %s graph without a reload", async (sample, label) => {
  const h = createHarness();
  const { data } = load({ getItem: () => null, setItem: () => {} });
  data.repositories.repositories[0].codeMap = { ...codeGraphSamples[sample] };
  if (sample === "behind") data.repositories.repositories[0].codeMap.state = "none";
  h.setRaw(JSON.stringify(data));
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <RepositoryDetail id="repository-1" projectId={h.projectId} />
      </StudioProvider>
    </LocaleProvider>,
  );
  expect(await screen.findByText(label, { selector: "span" })).toBeInTheDocument();
  data.repositories.repositories[0].codeMap = { ...codeGraphSamples.current };
  h.setRaw(JSON.stringify(data));
  expect(await screen.findByText("Up to date", {}, { timeout: 7000 })).toBeInTheDocument();
});

it("explains a refused rebuild", async () => {
  const h = createHarness();
  vi.spyOn(h.client, "codeMapCommand").mockResolvedValue({
    kind: "blocked",
    reasons: ["code_map_unavailable"],
  });
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <RepositoryDetail id="repository-1" projectId={h.projectId} />
      </StudioProvider>
    </LocaleProvider>,
  );
  await userEvent.click(await screen.findByRole("button", { name: "Rebuild" }));
  expect(await screen.findByText("The graph cannot be rebuilt for this repository now.")).toBeInTheDocument();
});

it("toggles the graph and reconciles an unknown response with the same key", async () => {
  const h = createHarness();
  const command = vi.spyOn(h.client, "codeMapCommand");
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <RepositoryDetail id="repository-1" projectId={h.projectId} />
      </StudioProvider>
    </LocaleProvider>,
  );
  const toggle = await screen.findByRole("switch", { name: "Use code graph" });
  h.dropNextResponse();
  await userEvent.click(toggle);
  expect(
    await screen.findByText("Result unknown. Check again using the same command key."),
  ).toBeInTheDocument();
  await userEvent.click(screen.getByRole("button", { name: "Check again with the same key" }));
  await waitFor(() => expect(command).toHaveBeenCalledTimes(2));
  expect(command.mock.calls[1][0]).toEqual(command.mock.calls[0][0]);
  await waitFor(() => expect(toggle).toHaveAttribute("aria-checked", "false"));
  expect(screen.getByRole("button", { name: "Rebuild" })).toBeDisabled();
  await userEvent.click(toggle);
  await waitFor(() => expect(toggle).toHaveAttribute("aria-checked", "true"));
});

it("locks graph controls offline", async () => {
  const h = createHarness();
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <RepositoryDetail id="repository-1" projectId={h.projectId} />
      </StudioProvider>
    </LocaleProvider>,
  );
  const toggle = await screen.findByRole("switch", { name: "Use code graph" });
  act(() => window.dispatchEvent(new Event("offline")));
  expect(toggle).toBeDisabled();
  expect(screen.getByRole("button", { name: "Rebuild" })).toBeDisabled();
  act(() => window.dispatchEvent(new Event("online")));
});

it("requests a rebuild", async () => {
  const h = createHarness();
  const command = vi.spyOn(h.client, "codeMapCommand");
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <RepositoryDetail id="repository-1" projectId={h.projectId} />
      </StudioProvider>
    </LocaleProvider>,
  );
  await userEvent.click(await screen.findByRole("button", { name: "Rebuild" }));
  await waitFor(() =>
    expect(command).toHaveBeenCalledWith(expect.objectContaining({ repositoryId: "repository-1" })),
  );
  expect(await screen.findByText("Queued")).toBeInTheDocument();
});

it.each([
  [
    "en",
    "Rebuild",
    "Result unknown. Check again using the same command key.",
    "Check again with the same key",
    "Queued",
  ],
  [
    "vi",
    "Dựng lại",
    "Chưa rõ kết quả. Hãy kiểm tra lại bằng cùng khóa lệnh.",
    "Kiểm tra lại bằng cùng khóa",
    "Đang chờ",
  ],
] as const)(
  "reconciles an uncertain rebuild in %s",
  async (locale, rebuildLabel, unknownLabel, retryLabel, queuedLabel) => {
    localStorage.setItem("aegisflow.locale", locale);
    const h = createHarness();
    const command = vi.spyOn(h.client, "codeMapCommand");
    render(
      <LocaleProvider>
        <StudioProvider client={h.client}>
          <RepositoryDetail id="repository-1" projectId={h.projectId} />
        </StudioProvider>
      </LocaleProvider>,
    );
    const rebuild = await screen.findByRole("button", { name: rebuildLabel });
    h.dropNextResponse();
    await userEvent.click(rebuild);
    expect(await screen.findByText(unknownLabel)).toBeInTheDocument();
    const retry = screen.getByRole("button", { name: retryLabel });
    await waitFor(() => expect(retry).toHaveFocus());
    await userEvent.click(retry);
    await waitFor(() => expect(command).toHaveBeenCalledTimes(2));
    expect(command.mock.calls[1][0]).toEqual(command.mock.calls[0][0]);
    expect(await screen.findByText(queuedLabel, { selector: "span" })).toBeInTheDocument();
    localStorage.clear();
  },
);

it.each([
  ["en", "Use code graph", "Rebuild", "The graph cannot be rebuilt for this repository now."],
  ["vi", "Dùng bản đồ mã", "Dựng lại", "Hiện không thể dựng lại bản đồ cho kho này."],
] as const)(
  "explains refusal and locks disconnected controls in %s",
  async (locale, switchLabel, rebuildLabel, refusal) => {
    localStorage.setItem("aegisflow.locale", locale);
    const h = createHarness();
    vi.spyOn(h.client, "codeMapCommand").mockResolvedValue({
      kind: "blocked",
      reasons: ["code_map_unavailable"],
    });
    render(
      <LocaleProvider>
        <StudioProvider client={h.client}>
          <RepositoryDetail id="repository-1" projectId={h.projectId} />
        </StudioProvider>
      </LocaleProvider>,
    );
    const toggle = await screen.findByRole("switch", { name: switchLabel });
    await userEvent.click(screen.getByRole("button", { name: rebuildLabel }));
    expect(await screen.findByText(refusal)).toBeInTheDocument();
    act(() => window.dispatchEvent(new Event("offline")));
    expect(toggle).toBeDisabled();
    expect(screen.getByRole("button", { name: rebuildLabel })).toBeDisabled();
    act(() => window.dispatchEvent(new Event("online")));
    localStorage.clear();
  },
);

it.each(["sync_failed", "clone_failed"] as const)(
  "offers the right recovery action for %s and retains the known commit",
  async (status) => {
    localStorage.setItem("aegisflow.locale", "en");
    const h = createHarness();
    const { data } = load({ getItem: () => null, setItem: () => {} });
    data.repositories.repositories[0].data.status = status;
    data.repositories.repositories[0].data.error_code = status;
    h.setRaw(JSON.stringify(data));
    const command = vi.spyOn(h.client, "repositoryCommand");
    render(
      <LocaleProvider>
        <StudioProvider client={h.client}>
          <RepositoryDetail id="repository-1" projectId={h.projectId} />
        </StudioProvider>
      </LocaleProvider>,
    );
    const binding = (await screen.findByText("Observed remote SHA")).parentElement!;
    expect(within(binding).getByText("1234567")).toBeInTheDocument();
    const sync = screen.getByRole("button", { name: "Fetch remote refs" });
    const clone = screen.getByRole("button", { name: "Clone repository" });
    const recovery = status === "sync_failed" ? sync : clone;
    expect(recovery).toBeEnabled();
    expect(recovery).toHaveClass("bg-primary");
    if (status === "clone_failed") expect(sync).toBeDisabled();
    await userEvent.click(recovery);
    await waitFor(() =>
      expect(command).toHaveBeenCalledWith(
        expect.objectContaining({
          action: status === "sync_failed" ? "sync" : "clone",
        }),
      ),
    );
    expect(within(binding).getByText("1234567")).toBeInTheDocument();
    await userEvent.click(await screen.findByRole("button", { name: "Check operation result" }));
    await waitFor(async () =>
      expect((await h.client.getRepository(h.projectId, "repository-1")).status).toBe("ready"),
    );
    localStorage.clear();
  },
);

it.each([
  ["en", "The network failed. It is safe to try again."],
  ["vi", "Kết nối mạng thất bại. Bạn có thể thử lại an toàn."],
] as const)("explains network failure in %s", (locale, message) => {
  localStorage.setItem("aegisflow.locale", locale);
  render(
    <LocaleProvider>
      <OperationLog
        operations={[
          {
            data: {
              action: "sync",
              epoch: 0,
              error_code: "network_failed",
              operation_id: "op",
              project_id: "project",
              repository_id: "repo",
              status: "failed",
            },
            startedAt: "2026-01-01T00:00:00Z",
            finishedAt: null,
            retryEligible: true,
          },
        ]}
      />
    </LocaleProvider>,
  );
  expect(screen.getByText(message)).toBeInTheDocument();
  localStorage.clear();
});
function renderList(h = createHarness({ allProjects: true })) {
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <RepositoryList />
      </StudioProvider>
    </LocaleProvider>,
  );
  return h;
}
it("aggregates readable projects with one list call per project and isolates a project failure", async () => {
  const h = createHarness({ allProjects: true });
  const list = h.client.listRepositories.bind(h.client);
  const spy = vi
    .spyOn(h.client, "listRepositories")
    .mockImplementation((id, cursor) =>
      id === h.foreignProjectId ? Promise.reject(Error("fixture_error")) : list(id, cursor),
    );
  renderList(h);
  expect(await screen.findByRole("link", { name: "Manage Notes" })).toBeInTheDocument();
  expect(screen.getByText("Could not load repositories for Agent Kit. Try again.")).toBeInTheDocument();
  expect(screen.getByText("Reading List")).toBeInTheDocument();
  expect(spy.mock.calls.map(([id]) => id).sort()).toEqual([
    "fixture-reading",
    "fixture-sandbox",
    "fixture-workspace",
  ]);
});
it("shows the repository workspace summary and compact management rows", async () => {
  localStorage.setItem("aegisflow.locale", "en");
  renderList();
  expect(await screen.findByRole("heading", { name: "Repositories", level: 1 })).toBeInTheDocument();
  expect(await screen.findByText("Registered repositories")).toBeInTheDocument();
  expect(screen.getByText("Clones ready")).toBeInTheDocument();
  expect(screen.getByText("Requests running")).toBeInTheDocument();
  expect(screen.getByRole("link", { name: "Manage Notes" })).toBeInTheDocument();
  const row = screen.getByRole("link", { name: "Manage Notes" }).closest("tr")!;
  expect(row.querySelectorAll("td[data-label]")).toHaveLength(4);
  expect(screen.getAllByText(/Read [✓—]/).length).toBeGreaterThan(0);
  expect(screen.getAllByText(/Push [✓—]/).length).toBeGreaterThan(0);
  expect(screen.getAllByText(/PR [✓—]/).length).toBeGreaterThan(0);
  localStorage.clear();
});
it("locks adding a repository from the page header while offline", async () => {
  renderList();
  await waitFor(() => expect(screen.getByRole("button", { name: "Add repository" })).toBeEnabled());
  act(() => window.dispatchEvent(new Event("offline")));
  expect(screen.getByRole("button", { name: "Add repository" })).toBeDisabled();
});
it("invalidates checked evidence visibly when URL or profile changes, then registers only in an unbound project", async () => {
  const user = userEvent.setup();
  renderList();
  await user.click(await screen.findByRole("button", { name: "Add repository" }));
  const dialog = screen.getByRole("dialog");
  expect(within(dialog).getByText("GitHub URL")).toHaveClass("block");
  expect(within(dialog).getByLabelText("GitHub URL")).toHaveClass("w-full");
  expect(within(dialog).queryByRole("option", { name: "Notes" })).not.toBeInTheDocument();
  await user.type(within(dialog).getByLabelText("GitHub URL"), "git@github.com:example/reading-list.git");
  await user.selectOptions(within(dialog).getByLabelText("Project"), "fixture-reading");
  await user.selectOptions(within(dialog).getByLabelText("Profile reference"), "github-read");
  expect(within(dialog).getAllByText("Not checked")).toHaveLength(3);
  await user.click(within(dialog).getByRole("button", { name: "Check permissions" }));
  expect(await within(dialog).findByText("Yes")).toBeInTheDocument();
  fireEvent.change(within(dialog).getByLabelText("GitHub URL"), {
    target: { value: "https://github.com/example/reading" },
  });
  expect(within(dialog).getByText("Details changed. Check permissions again.")).toBeInTheDocument();
  expect(within(dialog).getByRole("button", { name: "Confirm registration" })).toBeDisabled();
  await user.click(within(dialog).getByRole("button", { name: "Check permissions" }));
  await within(dialog).findByText("Yes");
  await user.selectOptions(within(dialog).getByLabelText("Profile reference"), "github-delivery");
  expect(within(dialog).getByRole("button", { name: "Confirm registration" })).toBeDisabled();
  await user.click(within(dialog).getByRole("button", { name: "Check permissions" }));
  await waitFor(() =>
    expect(within(dialog).getByRole("button", { name: "Confirm registration" })).toBeEnabled(),
  );
  await user.click(within(dialog).getByRole("button", { name: "Confirm registration" }));
  expect(await screen.findByRole("link", { name: "Manage Reading List" })).toBeInTheDocument();
});
it("shows Vietnamese permissions, clone path and a confirmation that names affected requests", async () => {
  localStorage.setItem("aegisflow.locale", "vi");
  const h = createHarness();
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <RepositoryDetail id="repository-1" projectId={h.projectId} />
      </StudioProvider>
    </LocaleProvider>,
  );
  expect(await screen.findByRole("heading", { name: "example/notes", level: 1 })).toBeInTheDocument();
  expect(screen.getByText("Đường dẫn bản clone chỉ đọc")).toBeInTheDocument();
  expect(screen.getAllByText("Có")).toHaveLength(3);
  await userEvent.click(screen.getByRole("button", { name: "Lưu trữ binding" }));
  const dialog = screen.getByRole("dialog");
  expect(within(dialog).getByText(/example\/notes/)).toBeInTheDocument();
  expect(within(dialog).getByText("REQ-071")).toBeInTheDocument();
  await userEvent.click(within(dialog).getByRole("button", { name: "Xác nhận lưu trữ" }));
  expect(await screen.findByText("Các yêu cầu đang hoạt động chặn việc lưu trữ.")).toBeInTheDocument();
  localStorage.clear();
});
it("shows an unknown repository as not found with a back link", async () => {
  const h = createHarness();
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <RepositoryDetail id="unknown" projectId={h.projectId} />
      </StudioProvider>
    </LocaleProvider>,
  );
  expect(await screen.findByText("Repository not found or unavailable.")).toBeInTheDocument();
  expect(screen.getByRole("link", { name: "Back to repositories" })).toHaveAttribute(
    "href",
    "/workspace/repositories",
  );
});

it("reconciles an uncertain write with the original key even after the binding revision changed", async () => {
  const h = createHarness();
  const command = vi.spyOn(h.client, "repositoryCommand");
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <RepositoryDetail id="repository-1" projectId={h.projectId} />
      </StudioProvider>
    </LocaleProvider>,
  );
  await screen.findByRole("heading", { name: "example/notes", level: 1 });
  h.dropNextResponse();
  await userEvent.click(screen.getByRole("button", { name: /^Fetch remote refs$/ }));
  expect(
    await screen.findByText("Result unknown. Check again using the same command key."),
  ).toBeInTheDocument();
  await userEvent.click(screen.getByRole("button", { name: "Check again with the same key" }));
  await waitFor(() => expect(command).toHaveBeenCalledTimes(2));
  expect(command.mock.calls[1][0].idempotencyKey).toBe(command.mock.calls[0][0].idempotencyKey);
  expect(command.mock.calls[1][0].revision).toBe(command.mock.calls[0][0].revision);
  expect(await h.client.listRepositoryOperations(h.projectId, "repository-1")).toHaveLength(1);
  const region = await screen.findByRole("region", { name: "Operation log" });
  const headers = within(region)
    .getAllByRole("columnheader")
    .slice(1)
    .map((h) => h.textContent);
  for (const row of within(region).getAllByRole("row").slice(1))
    expect(
      Array.from(row.querySelectorAll("td[data-label]"), (cell) => cell.getAttribute("data-label")),
    ).toEqual(headers);
});

it("does not accept an operation identifier from another repository in the URL", async () => {
  const h = createHarness();
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <RepositoryDetail id="repository-1" projectId={h.projectId} operationId="unknown-operation" />
      </StudioProvider>
    </LocaleProvider>,
  );
  expect(await screen.findByText("Repository not found or unavailable.")).toBeInTheDocument();
  expect(screen.getByRole("link", { name: "Back to repositories" })).toBeInTheDocument();
});

it("refreshes a project row when another tab registers a repository", async () => {
  const h = renderList();
  await screen.findByRole("link", { name: "Manage Notes" });
  await h.secondTab().registerRepository({
    projectId: "fixture-reading",
    idempotencyKey: "other-tab-add",
    url: "https://github.com/example/reading-list",
    profileRef: "github-read",
  });
  expect(await screen.findByRole("link", { name: "Manage Reading List" })).toBeInTheDocument();
});

it("links to readable project stacks from repository details without blocking on failure", async () => {
  localStorage.setItem("aegisflow.locale", "en");
  const h = createHarness();
  const view = render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <RepositoryDetail id="repository-1" projectId={h.projectId} />
      </StudioProvider>
    </LocaleProvider>,
  );
  expect(await screen.findByRole("link", { name: "Project stacks" })).toHaveAttribute(
    "href",
    `/projects/${h.projectId}/library`,
  );
  view.unmount();
  vi.spyOn(h.client, "projectLibrary").mockRejectedValue(new Error("offline"));
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <RepositoryDetail id="repository-1" projectId={h.projectId} />
      </StudioProvider>
    </LocaleProvider>,
  );
  expect(await screen.findByRole("heading", { name: "example/notes" })).toBeInTheDocument();
  expect(screen.queryByRole("link", { name: "Project stacks" })).not.toBeInTheDocument();
});

it("mounts the private token form on the repository page and clears the field after sending", async () => {
  const h = createHarness();
  const send = vi.spyOn(h.client, "saveGitHubToken");
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <RepositoryDetail id="repository-1" projectId={h.projectId} />
      </StudioProvider>
    </LocaleProvider>,
  );
  const input = await screen.findByLabelText("GitHub token");
  await waitFor(() => expect(screen.getByRole("button", { name: "Check and save" })).toBeDisabled());
  fireEvent.change(input, { target: { value: ["github", "pat", "a".repeat(32)].join("_") } });
  await userEvent.click(screen.getByRole("button", { name: "Check and save" }));
  expect(input).toHaveValue("");
  expect(send).toHaveBeenCalledOnce();
  expect(await screen.findByText("Token stored")).toBeInTheDocument();
});

it("shows an unknown error code even when it matches an object property", async () => {
  const h = createHarness();
  const getView = h.client.getRepositoryView.bind(h.client);
  vi.spyOn(h.client, "getRepositoryView").mockImplementation(async (...args) => {
    const view = await getView(...args);
    return { ...view, codeMap: { ...view.codeMap, state: "failed", errorCode: "constructor" } };
  });
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <RepositoryDetail id="repository-1" projectId={h.projectId} />
      </StudioProvider>
    </LocaleProvider>,
  );
  expect(await screen.findByText("constructor")).toBeInTheDocument();
});
