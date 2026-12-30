import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { createHarness } from "@/lib/fixture/test-harness";
import { LocaleProvider } from "@/lib/i18n/provider";
import { StudioProvider } from "@/lib/studio-provider";
import { Library } from "./library";
import type { LibraryRefusal } from "@/lib/library";

it("imports the installed library once and refreshes the list", async () => {
  window.history.replaceState(null, "", "/library");
  const h = createHarness({ libraryOwner: true });
  const command = vi.spyOn(h.client, "libraryImport");
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <Library />
      </StudioProvider>
    </LocaleProvider>,
  );
  fireEvent.click(await screen.findByRole("button", { name: "Import library" }));
  const confirm = screen.getByRole("button", { name: "Confirm import" });
  fireEvent.click(confirm);
  fireEvent.click(confirm);
  expect(await screen.findByText("Library imported.")).toBeTruthy();
  expect(command).toHaveBeenCalledTimes(1);
});

it("approves a verified release with its revision and ETag", async () => {
  const h = createHarness({ libraryOwner: true });
  const list = await h.client.libraryReleases();
  if (list.kind !== "done") throw Error("fixture");
  const candidate = list.value.items.find((r) => r.state === "verified");
  if (!candidate) throw Error("fixture");
  window.history.replaceState(null, "", `/library?release=${candidate.digest}`);
  const command = vi.spyOn(h.client, "libraryApprove");
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <Library />
      </StudioProvider>
    </LocaleProvider>,
  );
  fireEvent.click(await screen.findByRole("button", { name: "Approve release" }));
  fireEvent.click(screen.getByRole("button", { name: "Confirm approval" }));
  await vi.waitFor(() => expect(command).toHaveBeenCalledTimes(1));
  expect(command.mock.calls[0][0]).toMatchObject({ digest: candidate.digest, revision: candidate.revision });
  expect(command.mock.calls[0][0].etag).toBeTruthy();
});

it("withdraws a source and shows the returned counts", async () => {
  const h = createHarness({ libraryOwner: true });
  const list = await h.client.libraryReleases();
  if (list.kind !== "done") throw Error("fixture");
  const digest = list.value.items[0].digest;
  const detail = await h.client.libraryRelease(digest);
  if (detail.kind !== "done") throw Error("fixture");
  const item = detail.value.value.items.find((i) => i.sources?.some((s) => s.digest && !s.revokedReason));
  if (!item) throw Error("fixture");
  window.history.replaceState(
    null,
    "",
    `/library?release=${digest}&stack=${item.stack ?? "foundation"}&item=${item.id}`,
  );
  const command = vi.spyOn(h.client, "libraryWithdraw");
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <Library />
      </StudioProvider>
    </LocaleProvider>,
  );
  fireEvent.click((await screen.findAllByRole("button", { name: "Withdraw source" }))[0]);
  fireEvent.change(screen.getByLabelText("Reason"), { target: { value: "rights" } });
  fireEvent.click(screen.getByRole("button", { name: "Confirm withdrawal" }));
  expect(await screen.findByText("Source withdrawn.")).toBeTruthy();
  expect(screen.getByText(/Items affected:/)).toBeTruthy();
  expect(command).toHaveBeenCalledTimes(1);
});

it("keeps a stale approval open and refreshes the current release", async () => {
  const h = createHarness({ libraryOwner: true });
  const list = await h.client.libraryReleases();
  if (list.kind !== "done") throw Error("fixture");
  const candidate = list.value.items.find((r) => r.state === "verified");
  if (!candidate) throw Error("fixture");
  window.history.replaceState(null, "", `/library?release=${candidate.digest}`);
  vi.spyOn(h.client, "libraryApprove").mockResolvedValue({ kind: "stale", currentRevision: 42 });
  const read = vi.spyOn(h.client, "libraryRelease");
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <Library />
      </StudioProvider>
    </LocaleProvider>,
  );
  fireEvent.click(await screen.findByRole("button", { name: "Approve release" }));
  fireEvent.click(screen.getByRole("button", { name: "Confirm approval" }));
  expect(await screen.findByText(/Current revision: 42/)).toBeTruthy();
  await vi.waitFor(() => expect(read.mock.calls.length).toBeGreaterThan(1));
  expect(screen.getByRole("dialog")).toBeTruthy();
});

it("downloads the export returned by the client", async () => {
  const h = createHarness({ libraryOwner: true });
  const list = await h.client.libraryReleases();
  if (list.kind !== "done") throw Error("fixture");
  window.history.replaceState(null, "", `/library?release=${list.value.items[0].digest}`);
  const read = vi.spyOn(h.client, "libraryExport");
  const create = vi.fn(() => "blob:test");
  const revoke = vi.fn();
  Object.assign(URL, { createObjectURL: create, revokeObjectURL: revoke });
  const click = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <Library />
      </StudioProvider>
    </LocaleProvider>,
  );
  fireEvent.click(await screen.findByRole("button", { name: "Download export" }));
  await vi.waitFor(() => expect(click).toHaveBeenCalledOnce());
  expect(read).toHaveBeenCalledWith(list.value.items[0].digest);
  expect(create).toHaveBeenCalledOnce();
  expect(revoke).toHaveBeenCalledWith("blob:test");
  click.mockRestore();
});

const refusals = [
  { code: "library_changed" },
  { code: "idempotency_conflict" },
  { code: "revoked" },
  { code: "library_missing" },
  { code: "invalid_request" },
  { code: "invalid_idempotency_key" },
  { code: "not_verified", ids: ["item-one"] },
  { code: "library_revoked", ids: ["item-one"] },
  { code: "unknown_stack", folder: "folder-one" },
  { code: "unsupported_version", folder: "folder-one" },
  { code: "invalid", folder: "folder-one" },
] satisfies LibraryRefusal[];

it.each(
  refusals.flatMap((refusal) =>
    (["import", "approve", "withdraw"] as const).map((operation) => ({ refusal, operation })),
  ),
)("shows $refusal.code for $operation with its details", async ({ refusal, operation }) => {
  const { LibraryActions } = await import("./actions");
  const { messages } = await import("./messages");
  const h = createHarness({ libraryOwner: true });
  vi.spyOn(h.client, "libraryImport").mockResolvedValue({ kind: "refused", ...refusal });
  vi.spyOn(h.client, "libraryApprove").mockResolvedValue({ kind: "refused", ...refusal });
  vi.spyOn(h.client, "libraryWithdraw").mockResolvedValue({ kind: "refused", ...refusal });
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <LibraryActions operation={operation} digest="example" revision={1} etag="tag" refresh={() => {}} />
      </StudioProvider>
    </LocaleProvider>,
  );
  fireEvent.click(
    await screen.findByRole("button", {
      name:
        operation === "import"
          ? "Import library"
          : operation === "approve"
            ? "Approve release"
            : "Withdraw source",
    }),
  );
  fireEvent.click(
    screen.getByRole("button", {
      name:
        operation === "import"
          ? "Confirm import"
          : operation === "approve"
            ? "Confirm approval"
            : "Confirm withdrawal",
    }),
  );
  expect(await screen.findByText(messages.en[refusal.code])).toBeTruthy();
  if ("ids" in refusal) expect(screen.getByText("item-one")).toBeTruthy();
  if ("folder" in refusal) expect(screen.getByText("folder-one")).toBeTruthy();
});

it("hides write actions from a reader", async () => {
  const h = createHarness({ libraryOwner: true });
  vi.spyOn(h.client, "viewerKind").mockResolvedValue("manager");
  window.history.replaceState(null, "", "/library");
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <Library />
      </StudioProvider>
    </LocaleProvider>,
  );
  await screen.findByText("r51");
  expect(screen.queryByRole("button", { name: "Import library" })).toBeNull();
});

it("shows the import dialog in Vietnamese", async () => {
  localStorage.setItem("aegisflow.locale", "vi");
  const h = createHarness({ libraryOwner: true });
  window.history.replaceState(null, "", "/library");
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <Library />
      </StudioProvider>
    </LocaleProvider>,
  );
  fireEvent.click(await screen.findByRole("button", { name: "Nhập thư viện" }));
  expect(screen.getByText(/Việc này chưa kích hoạt thư viện/)).toBeTruthy();
  localStorage.removeItem("aegisflow.locale");
});

it("sends the same command again when the server could not be reached, a new one after a refusal", async () => {
  const { LibraryActions } = await import("./actions");
  const h = createHarness({ libraryOwner: true });
  const send = vi
    .spyOn(h.client, "libraryImport")
    .mockResolvedValueOnce({ kind: "unavailable", code: "read_error" })
    .mockResolvedValueOnce({ kind: "refused", ...refusals[0] })
    .mockResolvedValue({ kind: "unavailable", code: "read_error" });
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <LibraryActions operation="import" digest="example" refresh={() => {}} />
      </StudioProvider>
    </LocaleProvider>,
  );
  fireEvent.click(await screen.findByRole("button", { name: "Import library" }));
  for (let i = 1; i <= 3; i++) {
    const confirm = await screen.findByRole("button", { name: "Confirm import" });
    await waitFor(() => expect(confirm).toBeEnabled());
    fireEvent.click(confirm);
    await waitFor(() => expect(send).toHaveBeenCalledTimes(i));
  }
  const keys = send.mock.calls.map(([input]) => input.key);
  expect(keys[1]).toBe(keys[0]);
  expect(keys[2]).not.toBe(keys[1]);
});

it("offers only the rights reason for a source that is already outdated", async () => {
  const { LibraryActions } = await import("./actions");
  const h = createHarness({ libraryOwner: true });
  const source = {
    repository: null,
    path: null,
    anchor: null,
    author: null,
    license: null,
    digest: "example",
    parentDigest: null,
    revokedReason: "outdated" as const,
    revokedRevision: 1,
  };
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <LibraryActions
          operation="withdraw"
          digest="example"
          source={source}
          refresh={() => {}}
          trigger={false}
        />
      </StudioProvider>
    </LocaleProvider>,
  );
  const reason = await screen.findByLabelText("Reason");
  expect(Array.from(reason.querySelectorAll("option"), (o) => o.value)).toEqual(["rights"]);
});
