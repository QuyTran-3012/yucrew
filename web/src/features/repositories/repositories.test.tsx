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
    expect(await screen.findByText("1234567")).toBeInTheDocument();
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
    expect(screen.getByText("1234567")).toBeInTheDocument();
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
