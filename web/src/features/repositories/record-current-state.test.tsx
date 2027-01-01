import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, it, vi } from "vitest";
import { LocaleProvider } from "@/lib/i18n/provider";
import { StudioProvider } from "@/lib/studio-provider";
import { createHarness } from "@/lib/fixture/test-harness";
import { RepositoryDetail } from "./repository-detail";
const push = vi.hoisted(() => vi.fn());
vi.mock("next/navigation", () => ({ useRouter: () => ({ push }) }));
it.each([
  ["vi", "Ghi hiện trạng", "Thao tác này tốn token."],
  ["en", "Record current state", "This action costs tokens."],
] as const)(
  "only records on explicit keyboard activation in %s and opens the request once",
  async (locale, label, warning) => {
    localStorage.setItem("aegisflow.locale", locale);
    push.mockClear();
    const h = createHarness();
    const command = vi.spyOn(h.client, "recordCurrentState");
    render(
      <LocaleProvider>
        <StudioProvider client={h.client}>
          <RepositoryDetail id="repository-1" projectId={h.projectId} />
        </StudioProvider>
      </LocaleProvider>,
    );
    const button = await screen.findByRole("button", { name: label });
    expect(screen.getByText(warning, { exact: false })).toBeInTheDocument();
    expect(screen.getByText("docs/architecture/current-state.md")).toBeInTheDocument();
    expect(screen.getByText("docs/design-system.md")).toBeInTheDocument();
    expect(command).not.toHaveBeenCalled();
    button.focus();
    await userEvent.keyboard("{Enter}{Enter}");
    await waitFor(() => expect(push).toHaveBeenCalledOnce());
    expect(command).toHaveBeenCalledOnce();
    expect(push).toHaveBeenCalledWith(
      expect.stringMatching(/^\/requests\/REQ-\d+\?project=fixture-workspace$/),
    );
    localStorage.clear();
  },
);

it.each(["vi", "en"] as const)("reconciles a lost response using the same key in %s", async (locale) => {
  localStorage.setItem("aegisflow.locale", locale);
  push.mockClear();
  const h = createHarness();
  const command = vi.spyOn(h.client, "recordCurrentState");
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <RepositoryDetail id="repository-1" projectId={h.projectId} />
      </StudioProvider>
    </LocaleProvider>,
  );
  const button = await screen.findByRole("button", {
    name: locale === "vi" ? "Ghi hiện trạng" : "Record current state",
  });
  h.dropNextResponse();
  await userEvent.click(button);
  const retry = await screen.findByRole("button", {
    name: locale === "vi" ? "Kiểm tra lại bằng cùng khóa" : "Check again with the same key",
  });
  await userEvent.click(retry);
  await waitFor(() => expect(push).toHaveBeenCalledOnce());
  expect(command).toHaveBeenCalledTimes(2);
  expect(command.mock.calls[1][0]).toEqual(command.mock.calls[0][0]);
  localStorage.clear();
});
it.each([
  "documents_exist",
  "repository_base_unreadable",
  "empty_repository_use_feature",
  "clone_required",
  "read_required",
  "repository_disabled",
  "project_unavailable",
  "snapshot_incompatible",
  "snapshot_missing",
  "snapshot_invalid",
  "snapshot_corrupt",
  "invalid_idempotency_key",
] as const)("translates API refusal %s in both languages", async (code) => {
  const messages = await import("./messages");
  for (const locale of ["vi", "en"] as const) {
    localStorage.setItem("aegisflow.locale", locale);
    const h = createHarness();
    vi.spyOn(h.client, "recordCurrentState").mockResolvedValue({ kind: "blocked", reasons: [code] });
    const view = render(
      <LocaleProvider>
        <StudioProvider client={h.client}>
          <RepositoryDetail id="repository-1" projectId={h.projectId} />
        </StudioProvider>
      </LocaleProvider>,
    );
    await userEvent.click(
      await screen.findByRole("button", {
        name: locale === "vi" ? "Ghi hiện trạng" : "Record current state",
      }),
    );
    expect(await screen.findByText(messages[locale][`repositories.reason.${code}`])).toBeInTheDocument();
    view.unmount();
  }
  localStorage.clear();
});

it("double click creates one request", async () => {
  localStorage.setItem("aegisflow.locale", "en");
  push.mockClear();
  const h = createHarness();
  const before = (await h.client.snapshot(h.projectId)).requests.length;
  const command = vi.spyOn(h.client, "recordCurrentState");
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <RepositoryDetail id="repository-1" projectId={h.projectId} />
      </StudioProvider>
    </LocaleProvider>,
  );
  await userEvent.dblClick(await screen.findByRole("button", { name: "Record current state" }));
  await waitFor(() => expect(push).toHaveBeenCalledOnce());
  expect(command).toHaveBeenCalledOnce();
  expect((await h.client.snapshot(h.projectId)).requests).toHaveLength(before + 1);
  localStorage.clear();
});

it.each(["vi", "en"] as const)("explains a late owner refusal in %s", async (locale) => {
  const { en, vi: vietnamese } = await import("./messages");
  localStorage.setItem("aegisflow.locale", locale);
  const h = createHarness();
  vi.spyOn(h.client, "recordCurrentState").mockRejectedValue(Error("owner_required"));
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <RepositoryDetail id="repository-1" projectId={h.projectId} />
      </StudioProvider>
    </LocaleProvider>,
  );
  await userEvent.click(
    await screen.findByRole("button", { name: locale === "vi" ? "Ghi hiện trạng" : "Record current state" }),
  );
  expect(
    await screen.findByText((locale === "vi" ? vietnamese : en)["repositories.reason.owner_required"]),
  ).toBeInTheDocument();
  localStorage.clear();
});

it.each([false, undefined])("denies recording when write permission is %s", async (canWrite) => {
  localStorage.setItem("aegisflow.locale", "en");
  const h = createHarness();
  const read = h.client.getRepositoryView.bind(h.client);
  vi.spyOn(h.client, "getRepositoryView").mockImplementation(async (...args) => ({
    ...(await read(...args)),
    canWrite,
  }));
  const command = vi.spyOn(h.client, "recordCurrentState");
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <RepositoryDetail id="repository-1" projectId={h.projectId} />
      </StudioProvider>
    </LocaleProvider>,
  );
  expect(await screen.findByRole("button", { name: "Record current state" })).toBeDisabled();
  expect(command).not.toHaveBeenCalled();
  localStorage.clear();
});
