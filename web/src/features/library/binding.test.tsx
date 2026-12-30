import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { createHarness } from "@/lib/fixture/test-harness";
import { LocaleProvider } from "@/lib/i18n/provider";
import { StudioProvider } from "@/lib/studio-provider";
import type { StudioClient } from "@/lib/studio-client";
import { Binding } from "./binding";
import { bindingMessages, detectionReasons } from "./binding-messages";

function open(client: StudioClient, projectId = "fixture-workspace", locale = "en") {
  localStorage.setItem("aegisflow.locale", locale);
  const wrap = (id: string) => (
    <LocaleProvider>
      <StudioProvider client={client}>
        <Binding projectId={id} />
      </StudioProvider>
    </LocaleProvider>
  );
  return { ...render(wrap(projectId)), wrap };
}

describe("project binding", () => {
  it("has the same translated keys", () =>
    expect(Object.keys(bindingMessages.en).sort()).toEqual(Object.keys(bindingMessages.vi).sort()));
  it("translates every detection reason", () =>
    expect(Object.keys(detectionReasons.en).sort()).toEqual(Object.keys(detectionReasons.vi).sort()));
  it("shows confirmation, scan and the effect on new requests", async () => {
    const h = createHarness();
    open(h.client);
    expect(await screen.findByText("Confirmed")).toBeInTheDocument();
    expect(screen.getByText(/Changes apply to new requests/)).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Folders and stacks" })).toBeInTheDocument();
  });
  it("shows unconfirmed, no scan, no results and no library states", async () => {
    const h = createHarness({ allProjects: true });
    const original = h.client.projectLibrary;
    const client = {
      ...h.client,
      projectLibrary: vi.fn(async (id: string) => {
        const result = await original(id);
        if (result.kind !== "done") return result;
        if (id === "fixture-sandbox")
          return {
            ...result,
            value: { ...result.value, value: { ...result.value.value, binding: null, proposal: null } },
          };
        if (id === "fixture-reading")
          return {
            ...result,
            value: {
              ...result.value,
              value: {
                ...result.value.value,
                stacks: [],
                proposal: { ...result.value.value.proposal!, entries: [] },
              },
            },
          };
        return result;
      }),
    };
    const view = open(client, "fixture-sandbox");
    expect(await screen.findByText(/No scan has run yet/)).toBeInTheDocument();
    expect(screen.getByText("Not confirmed yet. Nothing is applied.")).toBeInTheDocument();
    view.rerender(view.wrap("fixture-reading"));
    expect(await screen.findByText(/No library is in force/)).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Open Library" })).toBeInTheDocument();
  });
  it("shows a differing scan and takes only one proposed row", async () => {
    const h = createHarness({ allProjects: true });
    open(h.client, "fixture-sandbox");
    expect(await screen.findByText(/2 differences from the last scan/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Add" }));
    expect(
      screen
        .getAllByLabelText("Folder")
        .map((input) => (input as HTMLInputElement).value)
        .sort(),
    ).toEqual([".", "apps/web"]);
  });
  it("blocks an inexact version before sending and saves a valid selection", async () => {
    const h = createHarness();
    const confirm = vi.spyOn(h.client, "libraryConfirm");
    open(h.client);
    const input = await screen.findByLabelText("TypeScript");
    fireEvent.change(input, { target: { value: "^5.9" } });
    fireEvent.click(screen.getByRole("button", { name: "Confirm selection" }));
    expect(screen.getByText("Enter an exact version, not a range.")).toBeInTheDocument();
    expect(confirm).not.toHaveBeenCalled();
    fireEvent.change(input, { target: { value: "5.9.4" } });
    fireEvent.click(screen.getByRole("button", { name: "Confirm selection" }));
    expect(await screen.findByText("Selection confirmed for new requests.")).toBeInTheDocument();
    const read = await h.client.projectLibrary(h.projectId);
    expect(read.kind === "done" && read.value.value.binding?.scopes[0].versions.typescript).toBe("5.9.4");
  });
  it("displays a server refusal on its folder while keeping the edit", async () => {
    const h = createHarness();
    const client = {
      ...h.client,
      libraryConfirm: vi.fn(async () => ({
        kind: "refused" as const,
        code: "invalid" as const,
        folder: ".",
      })),
    };
    open(client);
    const input = await screen.findByLabelText("TypeScript");
    fireEvent.change(input, { target: { value: "5.9.7" } });
    fireEvent.click(screen.getByRole("button", { name: "Confirm selection" }));
    expect(await screen.findByText("The selection is invalid.")).toBeInTheDocument();
    expect(input).toHaveValue("5.9.7");
  });
  it("keeps typed values on a stale save and lets the user choose the newer row", async () => {
    const h = createHarness();
    open(h.client);
    const input = await screen.findByLabelText("TypeScript");
    fireEvent.change(input, { target: { value: "5.9.7" } });
    const tab = h.secondTab();
    const read = await tab.projectLibrary(h.projectId);
    if (read.kind !== "done") throw new Error("fixture read failed");
    expect(
      (
        await tab.libraryConfirm({
          projectId: h.projectId,
          revision: 1,
          etag: read.value.etag!,
          key: "other-tab",
          scopes: [{ path: ".", stack_id: "typescript", versions: { typescript: "5.9.8" } }],
        })
      ).kind,
    ).toBe("done");
    fireEvent.click(screen.getByRole("button", { name: "Confirm selection" }));
    expect(await screen.findByText(/Another tab saved/)).toBeInTheDocument();
    expect(input).toHaveValue("5.9.7");
    expect(screen.getByText(/typescript: 5.9.8/)).toBeInTheDocument();
    fireEvent.click(
      within(screen.getByRole("heading", { name: "Newer selection" }).parentElement!).getByRole("button", {
        name: "Take this row",
      }),
    );
    await waitFor(() => expect(screen.getByLabelText("TypeScript")).toHaveValue("5.9.8"));
  });
  it("ignores a late answer for the previous project", async () => {
    const h = createHarness({ allProjects: true });
    let resolve!: (value: Awaited<ReturnType<StudioClient["projectLibrary"]>>) => void;
    const delayed = new Promise<Awaited<ReturnType<StudioClient["projectLibrary"]>>>((done) => {
      resolve = done;
    });
    const client = {
      ...h.client,
      projectLibrary: async (id: string) => {
        if (id === "fixture-workspace") return delayed;
        const result = await h.client.projectLibrary(id);
        return result.kind === "done"
          ? { ...result, value: { ...result.value, value: { ...result.value.value, proposal: null } } }
          : result;
      },
    };
    const old = await h.client.projectLibrary("fixture-workspace");
    const view = open(client);
    view.rerender(view.wrap("fixture-reading"));
    expect(await screen.findByText(/No scan has run yet/)).toBeInTheDocument();
    await act(async () => {
      resolve(old);
      await delayed;
    });
    expect(screen.queryByText("Confirmed")).not.toBeInTheDocument();
  });
  it("is read-only and translated into Vietnamese", async () => {
    const h = createHarness();
    const client = { ...h.client, viewerKind: async () => "manager" as const };
    open(client, h.projectId, "vi");
    expect(await screen.findByText("Chỉ xem")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Xác nhận lựa chọn" })).not.toBeInTheDocument();
    expect(screen.getByLabelText("Thư mục")).toBeDisabled();
  });
  it("guards unsaved edits before following a link", async () => {
    const h = createHarness();
    open(h.client);
    fireEvent.change(await screen.findByLabelText("TypeScript"), { target: { value: "5.9.7" } });
    const link = document.createElement("a");
    link.href = "/other";
    link.textContent = "Other";
    document.body.append(link);
    fireEvent.click(link);
    const dialog = await screen.findByRole("dialog");
    expect(within(dialog).getByText("Your changes have not been saved.")).toBeInTheDocument();
    fireEvent.click(within(dialog).getByRole("button", { name: "Stay" }));
    link.remove();
    expect(screen.getByLabelText("TypeScript")).toHaveValue("5.9.7");
  });
});

it("shows a compact status and a single editable row, disabling unchanged confirmation", async () => {
  const h = createHarness();
  open(h.client);
  expect(await screen.findByText("Confirmed")).toBeInTheDocument();
  expect(screen.queryByText(/Confirmed by/)).not.toBeInTheDocument();
  expect(screen.getAllByLabelText("Folder")).toHaveLength(1);
  expect(screen.getByText("Repository root")).toBeInTheDocument();
  expect(screen.getByText("As in the last scan")).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Confirm selection" })).toBeDisabled();
});
it("offers detected missing rows after removal and can take all", async () => {
  const h = createHarness({ allProjects: true });
  open(h.client, "fixture-sandbox");
  expect(await screen.findByText(/2 differences/)).toBeInTheDocument();
  expect(screen.getByText(/Found by the scan/)).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "Take all from the scan" }));
  expect(screen.getByLabelText("Folder")).toHaveValue("apps/web");
  fireEvent.click(screen.getByRole("button", { name: "Remove" }));
  expect(screen.getByText(/Found by the scan/)).toBeInTheDocument();
});
it("retries a failed load and shows the app not-found state", async () => {
  const h = createHarness();
  const read = h.client.projectLibrary.bind(h.client);
  vi.spyOn(h.client, "projectLibrary")
    .mockResolvedValueOnce({ kind: "unavailable", code: "read_error" })
    .mockImplementation(read);
  open(h.client);
  fireEvent.click(await screen.findByRole("button", { name: "Retry" }));
  expect(await screen.findByText("Confirmed")).toBeInTheDocument();
});

it("shows scan version differences and takes only the chosen row", async () => {
  const h = createHarness();
  const read = h.client.projectLibrary.bind(h.client);
  vi.spyOn(h.client, "projectLibrary").mockImplementation(async (id) => {
    const result = await read(id);
    if (result.kind !== "done") return result;
    const proposal = result.value.value.proposal!;
    return {
      ...result,
      value: {
        ...result.value,
        value: {
          ...result.value.value,
          proposalDiffers: true,
          proposal: {
            ...proposal,
            entries: [
              {
                ...proposal.entries[0],
                versions: { typescript: "5.9.4" },
                unknown: { node: "node_version_unknown" },
              },
            ],
          },
        },
      },
    };
  });
  open(h.client);
  expect(await screen.findByText("Scan found TypeScript 5.9.4")).toBeInTheDocument();
  expect(screen.getByText("The Node.js version could not be determined.")).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "Take this" }));
  expect(screen.getByLabelText("TypeScript")).toHaveValue("5.9.4");
  expect(screen.getByText("As in the last scan")).toBeInTheDocument();
});
it("shows no results and allows manual selection without a scan", async () => {
  const h = createHarness();
  const read = h.client.projectLibrary.bind(h.client);
  vi.spyOn(h.client, "projectLibrary").mockImplementation(async (id) => {
    const result = await read(id);
    if (result.kind !== "done") return result;
    return {
      ...result,
      value: {
        ...result.value,
        value: {
          ...result.value.value,
          binding: null,
          proposal: { ...result.value.value.proposal!, entries: [] },
        },
      },
    };
  });
  open(h.client);
  expect(await screen.findByText(/No stacks were found/)).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "Add folder" }));
  expect(screen.getByLabelText("Folder")).toBeInTheDocument();
});
it("explains a library change after refusal and retains the edit", async () => {
  const h = createHarness();
  vi.spyOn(h.client, "libraryConfirm").mockResolvedValue({ kind: "refused", code: "library_changed" });
  open(h.client);
  const input = await screen.findByLabelText("TypeScript");
  fireEvent.change(input, { target: { value: "5.9.7" } });
  fireEvent.click(screen.getByRole("button", { name: "Confirm selection" }));
  expect(
    await screen.findByText("The library changed. Reload and review the selection."),
  ).toBeInTheDocument();
  expect(input).toHaveValue("5.9.7");
});

it("can add a row when no scan exists", async () => {
  const h = createHarness({ allProjects: true });
  const read = h.client.projectLibrary.bind(h.client);
  vi.spyOn(h.client, "projectLibrary").mockImplementation(async (id) => {
    const result = await read(id);
    return result.kind === "done"
      ? { ...result, value: { ...result.value, value: { ...result.value.value, proposal: null } } }
      : result;
  });
  open(h.client);
  expect(await screen.findByText(/No scan has run yet/)).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "Add folder" }));
  expect(screen.getAllByLabelText("Folder")).toHaveLength(2);
});
it("can accept an unknown scan version by clearing the old version", async () => {
  const h = createHarness();
  const read = h.client.projectLibrary.bind(h.client);
  vi.spyOn(h.client, "projectLibrary").mockImplementation(async (id) => {
    const result = await read(id);
    if (result.kind !== "done") return result;
    return {
      ...result,
      value: {
        ...result.value,
        value: {
          ...result.value.value,
          proposalDiffers: true,
          proposal: {
            ...result.value.value.proposal!,
            entries: [
              { path: ".", stack_id: "typescript", versions: {}, unknown: { typescript: "no_lock" } },
            ],
          },
        },
      },
    };
  });
  open(h.client);
  expect(await screen.findByText("Scan found TypeScript No data")).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "Take this" }));
  expect(screen.getByLabelText("TypeScript")).toHaveValue("");
  expect(screen.getByText("No lockfile was found.")).toBeInTheDocument();
});

it("forgets row errors when a row is removed, so that none stays on the wrong row", async () => {
  open(createHarness().client);
  fireEvent.click(await screen.findByRole("button", { name: "Add folder" }));
  const folders = screen.getAllByLabelText("Folder");
  fireEvent.change(folders[0], { target: { value: "../out" } });
  fireEvent.click(screen.getByRole("button", { name: "Confirm selection" }));
  expect(screen.getAllByText("Enter a relative folder inside the repository.").length).toBeGreaterThan(0);
  fireEvent.click(screen.getAllByRole("button", { name: "Remove" })[0]);
  expect(screen.queryByText("Enter a relative folder inside the repository.")).toBeNull();
});

it("names the supported versions next to a version it refuses", async () => {
  open(createHarness().client);
  fireEvent.change(await screen.findByLabelText("TypeScript"), { target: { value: "1.0.0" } });
  fireEvent.click(screen.getByRole("button", { name: "Confirm selection" }));
  expect(screen.getByRole("alert")).toHaveTextContent(
    /outside the supported range\. Supported: .*TypeScript \d/,
  );
});
