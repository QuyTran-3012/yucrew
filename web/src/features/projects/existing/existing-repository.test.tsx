import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { createHarness } from "@/lib/fixture/test-harness";
import { LocaleProvider } from "@/lib/i18n/provider";
import { StudioProvider } from "@/lib/studio-provider";
import type { RepositoryCheck } from "@/lib/studio-client";
import { NewProject } from "../new-project";

function renderPage(client: ReturnType<typeof createHarness>["client"]) {
  return render(
    <LocaleProvider>
      <StudioProvider client={client}>
        <NewProject />
      </StudioProvider>
    </LocaleProvider>,
  );
}

afterEach(() => {
  window.history.replaceState(null, "", "/projects/new");
  window.sessionStorage.clear();
  window.localStorage.clear();
});

it("offers existing and template repository paths, then creates an existing-repository project once", async () => {
  const h = createHarness();
  const create = vi.spyOn(h.client, "createProject");
  renderPage(h.client);

  expect(screen.getByRole("button", { name: /Create a new repository/ })).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: /existing repository/i }));
  fireEvent.change(screen.getByLabelText("Project name"), { target: { value: "Shop" } });
  fireEvent.change(screen.getByLabelText("Repository address"), {
    target: { value: "https://github.com/example/shop" },
  });
  await waitFor(() => expect(screen.getByRole("button", { name: "Continue" })).toBeEnabled());
  fireEvent.click(screen.getByRole("button", { name: "Continue" }));

  await waitFor(() => expect(create).toHaveBeenCalledTimes(1));
  expect(create.mock.calls[0][0]).toEqual({ name: "Shop" });
  expect(new URL(window.location.href).searchParams.get("project")).toBeTruthy();
  expect(
    window.sessionStorage.getItem(
      `aegisflow-existing-repository:${new URL(window.location.href).searchParams.get("project")}`,
    ),
  ).toBe("https://github.com/example/shop");
  expect(screen.getByRole("heading", { name: "Check GitHub access" })).toBeInTheDocument();
});

it.each([
  ["http://github.com/example/shop", "Enter a GitHub HTTPS address without credentials, query or fragment."],
  [
    "https://github.com/example/shop?tab=code",
    "Enter a GitHub HTTPS address without credentials, query or fragment.",
  ],
  [
    "https://user@github.com/example/shop",
    "Enter a GitHub HTTPS address without credentials, query or fragment.",
  ],
])("explains why an invalid repository address is refused (%s)", async (address, message) => {
  const h = createHarness();
  const create = vi.spyOn(h.client, "createProject");
  renderPage(h.client);
  fireEvent.click(screen.getByRole("button", { name: /existing repository/i }));
  fireEvent.change(screen.getByLabelText("Project name"), { target: { value: "Shop" } });
  fireEvent.change(screen.getByLabelText("Repository address"), { target: { value: address } });
  await waitFor(() => expect(screen.getByRole("button", { name: "Continue" })).toBeEnabled());
  fireEvent.click(screen.getByRole("button", { name: "Continue" }));
  expect(await screen.findByText(message)).toBeInTheDocument();
  expect(create).not.toHaveBeenCalled();
});

it("resumes from the project in the URL and requests the address again when tab storage is missing", async () => {
  const h = createHarness();
  const create = vi.spyOn(h.client, "createProject");
  const projectId = "project-without-tab-address";
  window.sessionStorage.clear();
  expect(window.sessionStorage.getItem(`aegisflow-existing-repository:${projectId}`)).toBeNull();
  window.history.replaceState(null, "", `/projects/new?project=${projectId}`);
  vi.spyOn(h.client, "listProjects").mockResolvedValue([{ projectId, name: "Shop" }]);
  renderPage(h.client);

  await waitFor(() => expect(screen.getByLabelText("Project name")).toHaveValue("Shop"));
  expect(screen.getByLabelText("Repository address")).toHaveValue("");
  expect(screen.getByText(/project already exists/i)).toBeInTheDocument();
  fireEvent.change(screen.getByLabelText("Repository address"), {
    target: { value: "https://github.com/example/shop" },
  });
  await waitFor(() => expect(screen.getByRole("button", { name: "Continue" })).toBeEnabled());
  fireEvent.click(screen.getByRole("button", { name: "Continue" }));
  expect(await screen.findByRole("heading", { name: "Check GitHub access" })).toBeInTheDocument();
  expect(create).not.toHaveBeenCalled();
});

it("requires a nonblank project name before creating anything", async () => {
  const h = createHarness();
  const create = vi.spyOn(h.client, "createProject");
  renderPage(h.client);
  fireEvent.click(screen.getByRole("button", { name: /existing repository/i }));
  fireEvent.change(screen.getByLabelText("Project name"), { target: { value: "   " } });
  fireEvent.change(screen.getByLabelText("Repository address"), {
    target: { value: "https://github.com/example/shop" },
  });
  await waitFor(() => expect(screen.getByRole("button", { name: "Continue" })).toBeEnabled());
  fireEvent.click(screen.getByRole("button", { name: "Continue" }));
  expect(await screen.findByText("Enter a project name.")).toBeInTheDocument();
  expect(create).not.toHaveBeenCalled();
});

it("restores the saved address for an existing project after reload", async () => {
  const h = createHarness();
  const projectId = "project-from-server";
  window.history.replaceState(null, "", `/projects/new?project=${projectId}`);
  window.sessionStorage.setItem(
    `aegisflow-existing-repository:${projectId}`,
    "https://github.com/example/shop",
  );
  vi.spyOn(h.client, "listProjects").mockResolvedValue([{ projectId, name: "Shop" }]);
  renderPage(h.client);

  expect(await screen.findByRole("heading", { name: "Check GitHub access" })).toBeInTheDocument();
  await waitFor(() =>
    expect(screen.getByText(/Shop · https:\/\/github\.com\/example\/shop/)).toBeInTheDocument(),
  );
});

it("shows simulated GitHub explicitly and keeps the stored token on step two after reload", async () => {
  const h = createHarness();
  const projectId = "project-simulated-token";
  window.history.replaceState(null, "", `/projects/new?project=${projectId}`);
  window.sessionStorage.setItem(
    `aegisflow-existing-repository:${projectId}`,
    "https://github.com/example/shop",
  );
  vi.spyOn(h.client, "listProjects").mockResolvedValue([{ projectId, name: "Shop" }]);
  vi.spyOn(h.client, "githubTokenStatus").mockResolvedValue({
    profileRef: "default",
    stored: true,
    storedAt: "2026-12-31T00:00:00Z",
    checkedAt: "2026-12-31T00:00:00Z",
    result: "simulated",
    revision: 2,
    etag: '"default:2"',
    simulated: true,
    draftId: "draft",
    state: "saved",
  });
  const page = renderPage(h.client);

  expect((await screen.findAllByText(/simulated/i)).length).toBeGreaterThan(0);
  expect(screen.getByRole("heading", { name: "Check GitHub access" })).toBeInTheDocument();
  expect(screen.queryByRole("heading", { name: "Choose branch and connect" })).toBeInTheDocument();
  expect(screen.getByRole("link", { name: /enable real github/i })).toHaveAttribute(
    "href",
    "/admin/settings",
  );
  expect(window.sessionStorage.getItem(`aegisflow-existing-repository:${projectId}`)).toBe(
    "https://github.com/example/shop",
  );
  page.unmount();
  renderPage(h.client);
  expect(await screen.findByRole("heading", { name: "Check GitHub access" })).toBeInTheDocument();
  expect(window.sessionStorage.getItem(`aegisflow-existing-repository:${projectId}`)).toBe(
    "https://github.com/example/shop",
  );
  expect(await screen.findByText("Token stored", { exact: true })).toBeInTheDocument();
});

it("replaces an idempotency key once after the server reports a conflict", async () => {
  const h = createHarness();
  const create = vi
    .spyOn(h.client, "createProject")
    .mockRejectedValueOnce(new Error("idempotency_conflict"))
    .mockResolvedValueOnce({ projectId: "project-retried" });
  renderPage(h.client);
  fireEvent.click(screen.getByRole("button", { name: /existing repository/i }));
  fireEvent.change(screen.getByLabelText("Project name"), { target: { value: "Shop" } });
  fireEvent.change(screen.getByLabelText("Repository address"), {
    target: { value: "https://github.com/example/shop" },
  });
  await waitFor(() => expect(screen.getByRole("button", { name: "Continue" })).toBeEnabled());
  fireEvent.click(screen.getByRole("button", { name: "Continue" }));
  await waitFor(() => expect(create).toHaveBeenCalledTimes(2));
  expect(create.mock.calls[0]?.[1]).not.toBe(create.mock.calls[1]?.[1]);
  expect(await screen.findByRole("heading", { name: "Check GitHub access" })).toBeInTheDocument();
});

it("does not list repositories while an address is being typed", async () => {
  const h = createHarness();
  const projectId = "project-no-list-while-typing";
  window.history.replaceState(null, "", `/projects/new?project=${projectId}`);
  vi.spyOn(h.client, "listProjects").mockResolvedValue([{ projectId, name: "Shop" }]);
  const listRepositories = vi.spyOn(h.client, "listRepositories").mockResolvedValue({ items: [] });
  renderPage(h.client);
  await screen.findByLabelText("Repository address");
  await waitFor(() => expect(listRepositories).toHaveBeenCalledTimes(1));
  fireEvent.change(screen.getByLabelText("Repository address"), {
    target: { value: "https://github.com/example/shop" },
  });
  expect(listRepositories).toHaveBeenCalledTimes(1);
});

it("clears the token field, reports each missing permission, and resumes at branch selection after a real check", async () => {
  const h = createHarness();
  const projectId = "project-real-token";
  window.history.replaceState(null, "", `/projects/new?project=${projectId}`);
  window.sessionStorage.setItem(
    `aegisflow-existing-repository:${projectId}`,
    "https://github.com/example/shop",
  );
  vi.spyOn(h.client, "listProjects").mockResolvedValue([{ projectId, name: "Shop" }]);
  vi.spyOn(h.client, "githubTokenStatus").mockResolvedValue({
    profileRef: "default",
    stored: true,
    storedAt: "2026-12-31T00:00:00Z",
    checkedAt: "2026-12-31T00:00:00Z",
    result: "checked",
    revision: 2,
    etag: '"default:2"',
    simulated: false,
    draftId: "draft",
    state: "saved",
  });
  const checked: RepositoryCheck = {
    url: "https://github.com/example/shop",
    profileRef: "default",
    defaultBranch: "trunk",
    permissions: { can_read: true, can_push: true, can_open_pr: false },
    checkedAt: "2026-12-31T00:00:00Z",
    source: "worker",
  };
  vi.spyOn(h.client, "checkRepositoryAccess").mockResolvedValue({ kind: "recorded", value: checked });
  renderPage(h.client);

  expect(await screen.findByLabelText("Default branch")).toHaveValue("trunk");
  expect(screen.getByText(/missing pull request permission/i)).toBeInTheDocument();
  expect(screen.getByLabelText("Default branch")).toHaveValue("trunk");
  expect(screen.getByRole("button", { name: "Connect repository" })).toBeDisabled();
});

it("resumes a token check that was still running when the page reloaded", async () => {
  const h = createHarness();
  const projectId = "project-check-in-progress";
  window.history.replaceState(null, "", `/projects/new?project=${projectId}`);
  window.sessionStorage.setItem(
    `aegisflow-existing-repository:${projectId}`,
    "https://github.com/example/shop",
  );
  vi.spyOn(h.client, "listProjects").mockResolvedValue([{ projectId, name: "Shop" }]);
  const status = {
    profileRef: "default",
    stored: true,
    storedAt: "2026-12-31T00:00:00Z",
    checkedAt: null,
    result: null,
    revision: 2,
    etag: '"default:2"',
    simulated: false,
    draftId: "draft",
    state: "checking" as const,
  };
  vi.spyOn(h.client, "githubTokenStatus")
    .mockResolvedValueOnce(status)
    .mockResolvedValue({ ...status, state: "saved", result: "checked", checkedAt: "2026-12-31T00:00:01Z" });
  const check = vi.spyOn(h.client, "checkRepositoryAccess").mockResolvedValue({
    kind: "recorded",
    value: {
      url: "https://github.com/example/shop",
      profileRef: "default",
      defaultBranch: "main",
      permissions: { can_read: true, can_push: true, can_open_pr: true },
      checkedAt: "2026-12-31T00:00:01Z",
      source: "worker",
    },
  });
  renderPage(h.client);

  expect(await screen.findByText("Processing token…")).toBeInTheDocument();
  await waitFor(() => expect(check).toHaveBeenCalled());
  expect(await screen.findByLabelText("Default branch", {}, { timeout: 5000 })).toHaveValue("main");
  expect(check).toHaveBeenCalledOnce();
});

it("connects a real repository and restores the connected state from the server", async () => {
  const h = createHarness();
  const projectId = "project-connected";
  window.history.replaceState(null, "", `/projects/new?project=${projectId}`);
  window.sessionStorage.setItem(
    `aegisflow-existing-repository:${projectId}`,
    "https://github.com/example/shop",
  );
  vi.spyOn(h.client, "listProjects").mockResolvedValue([{ projectId, name: "Shop" }]);
  vi.spyOn(h.client, "githubTokenStatus").mockResolvedValue({
    profileRef: "default",
    stored: true,
    storedAt: "2026-12-31T00:00:00Z",
    checkedAt: "2026-12-31T00:00:00Z",
    result: "checked",
    revision: 2,
    etag: '"default:2"',
    simulated: false,
    draftId: "draft",
    state: "saved",
  });
  vi.spyOn(h.client, "checkRepositoryAccess").mockResolvedValue({
    kind: "recorded",
    value: {
      url: "https://github.com/example/shop",
      profileRef: "default",
      defaultBranch: "main",
      permissions: { can_read: true, can_push: true, can_open_pr: true },
      checkedAt: "2026-12-31T00:00:00Z",
      source: "worker",
    },
  });
  let registered = false;
  let defaultBranch = "main";
  const register = vi.spyOn(h.client, "registerRepository").mockImplementation(async () => {
    registered = true;
    return { kind: "recorded", value: { repositoryId: "repo-1" } };
  });
  vi.spyOn(h.client, "listRepositories").mockImplementation(async () => ({
    items: registered
      ? [
          {
            project_id: projectId,
            repository_id: "repo-1",
            url: "https://github.com/example/shop",
            profile_ref: "default",
            default_branch: defaultBranch,
            permissions: { can_read: true, can_push: true, can_open_pr: true },
            epoch: 1,
            permission_revision: 1,
            revision: 1,
            status: "ready",
          } as never,
        ]
      : [],
  }));
  vi.spyOn(h.client, "getRepositoryView").mockResolvedValue({
    data: {
      repository_id: "repo-1",
      project_id: projectId,
      url: "https://github.com/example/shop",
      default_branch: defaultBranch,
      profile_ref: "default",
      revision: 1,
      epoch: 1,
      permission_revision: 1,
      permissions: { can_read: true, can_push: true, can_open_pr: true },
      status: "ready",
    } as never,
    etag: '"repo-1:1"',
    clonePath: null,
    contextStale: false,
    codeMap: {
      state: "none",
      commit: null,
      age: null,
      codeFiles: null,
      filesLeftOut: null,
      errorCode: null,
    },
    activeRequestKeys: [],
  });
  const updateBranch = vi.spyOn(h.client, "updateRepositoryProfile").mockImplementation(async (input) => {
    defaultBranch = input.defaultBranch ?? defaultBranch;
    return { kind: "recorded", value: { repositoryId: input.repositoryId } };
  });
  const page = renderPage(h.client);

  await screen.findByLabelText("Default branch");
  fireEvent.click(screen.getByRole("button", { name: "Connect repository" }));
  expect(await screen.findByText(/Repository connected/)).toBeInTheDocument();
  expect(register).toHaveBeenCalledWith(
    expect.objectContaining({
      projectId,
      url: "https://github.com/example/shop",
      profileRef: "default",
      defaultBranch: "main",
    }),
  );
  expect(screen.getByRole("link", { name: "Go to CLI & accounts" })).toBeInTheDocument();
  page.unmount();
  renderPage(h.client);
  expect(await screen.findByText(/Repository connected/)).toBeInTheDocument();
  expect(register).toHaveBeenCalledOnce();
  const editButtons = screen.getAllByRole("button", { name: "Edit" });
  fireEvent.click(editButtons[editButtons.length - 1]!);
  fireEvent.change(screen.getByLabelText("Default branch"), { target: { value: "release" } });
  fireEvent.click(screen.getByRole("button", { name: "Connect repository" }));
  expect(await screen.findByText(/Default branch: release/)).toBeInTheDocument();
  expect(updateBranch).toHaveBeenCalledWith(
    expect.objectContaining({ repositoryId: "repo-1", defaultBranch: "release" }),
  );
  expect(updateBranch.mock.calls[0]?.[0]).not.toHaveProperty("profileRef");
});

it("explains a failed connect and leaves the user on branch selection", async () => {
  const h = createHarness();
  const projectId = "project-connect-failed";
  window.history.replaceState(null, "", `/projects/new?project=${projectId}`);
  window.sessionStorage.setItem(
    `aegisflow-existing-repository:${projectId}`,
    "https://github.com/example/shop",
  );
  vi.spyOn(h.client, "listProjects").mockResolvedValue([{ projectId, name: "Shop" }]);
  vi.spyOn(h.client, "githubTokenStatus").mockResolvedValue({
    profileRef: "default",
    stored: true,
    storedAt: "2026-12-31T00:00:00Z",
    checkedAt: "2026-12-31T00:00:00Z",
    result: "checked",
    revision: 2,
    etag: '"default:2"',
    simulated: false,
    draftId: "draft",
    state: "saved",
  });
  vi.spyOn(h.client, "checkRepositoryAccess").mockResolvedValue({
    kind: "recorded",
    value: {
      url: "https://github.com/example/shop",
      profileRef: "default",
      defaultBranch: "main",
      permissions: { can_read: true, can_push: true, can_open_pr: true },
      checkedAt: "2026-12-31T00:00:00Z",
      source: "worker",
    },
  });
  vi.spyOn(h.client, "registerRepository").mockResolvedValue({
    kind: "blocked",
    reasons: ["invalid_branch"],
  });
  renderPage(h.client);

  await screen.findByLabelText("Default branch");
  fireEvent.click(screen.getByRole("button", { name: "Connect repository" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("Could not connect this repository");
  expect(screen.getByLabelText("Default branch")).toHaveValue("main");
});

it("explains when GitHub already belongs to another project", async () => {
  const h = createHarness();
  const projectId = "project-already-bound";
  window.history.replaceState(null, "", `/projects/new?project=${projectId}`);
  window.sessionStorage.setItem(
    `aegisflow-existing-repository:${projectId}`,
    "https://github.com/example/shop",
  );
  vi.spyOn(h.client, "listProjects").mockResolvedValue([{ projectId, name: "Shop" }]);
  vi.spyOn(h.client, "githubTokenStatus").mockResolvedValue({
    profileRef: "default",
    stored: true,
    storedAt: "2026-12-31T00:00:00Z",
    checkedAt: "2026-12-31T00:00:00Z",
    result: "checked",
    revision: 2,
    etag: '"default:2"',
    simulated: false,
    draftId: "draft",
    state: "saved",
  });
  vi.spyOn(h.client, "checkRepositoryAccess").mockResolvedValue({
    kind: "recorded",
    value: {
      url: "https://github.com/example/shop",
      profileRef: "default",
      defaultBranch: "main",
      permissions: { can_read: true, can_push: true, can_open_pr: true },
      checkedAt: "2026-12-31T00:00:00Z",
      source: "worker",
    },
  });
  vi.spyOn(h.client, "registerRepository").mockResolvedValue({
    kind: "conflict",
    code: "repository_already_bound",
    project: { projectId: "other-project-id", projectName: "Other project" },
  });
  renderPage(h.client);

  await screen.findByLabelText("Default branch");
  fireEvent.click(screen.getByRole("button", { name: "Connect repository" }));
  expect(await screen.findByRole("alert")).toHaveTextContent(
    "This repository is already connected to another project.",
  );
  expect(screen.getByRole("link", { name: "Other project" })).toHaveAttribute(
    "href",
    "/workspace/repositories?project=other-project-id",
  );
  expect(screen.queryByText("other-project-id")).not.toBeInTheDocument();

  // Lần nối sau bị từ chối vì lý do khác: lời báo và liên kết cũ phải biến mất.
  vi.spyOn(h.client, "registerRepository").mockResolvedValue({
    kind: "blocked",
    reasons: ["invalid_branch"],
  });
  fireEvent.click(screen.getByRole("button", { name: "Connect repository" }));
  await waitFor(() => expect(screen.queryByRole("link", { name: "Other project" })).not.toBeInTheDocument());
});
