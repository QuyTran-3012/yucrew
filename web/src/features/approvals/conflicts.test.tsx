import { screen, waitFor } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { LocaleProvider } from "@/lib/i18n/provider";
import { StudioProvider } from "@/lib/studio-provider";
import { createHarness } from "@/lib/fixture/test-harness";
import { renderRequest } from "@/features/requests/test-support";
import { ApprovalDetail } from "./approval-detail";
import { Conflicts } from "./conflicts";

it("shows overlapping paths and the remaining count as text", async () => {
  const h = createHarness();
  vi.spyOn(h.client, "conflicts").mockResolvedValue({
    planVersion: 1,
    items: [
      {
        id: "other",
        key: "REQ-2",
        title: "<b>Untrusted</b>",
        status: "queued",
        planVersion: 1,
        files: [["src/a", "src/b"]],
        filesCount: 4,
        shared: [],
        dependsOn: null,
      },
    ],
  });
  renderRequest(<Conflicts projectId={h.projectId} requestId="first" />, h);
  expect(await screen.findByText(/<b>Untrusted<\/b>/)).toBeVisible();
  expect(screen.getByText(/and 3 more/)).toBeVisible();
});

it("reports a failed check without claiming there are no conflicts", async () => {
  const h = createHarness();
  vi.spyOn(h.client, "conflicts").mockRejectedValue(new Error("lost"));
  renderRequest(<Conflicts projectId={h.projectId} requestId="first" />, h);
  expect(await screen.findByRole("alert")).toHaveTextContent("Conflict check failed.");
});

it("ignores a late answer for the previous request", async () => {
  const h = createHarness();
  let resolve!: (value: Awaited<ReturnType<typeof h.client.conflicts>>) => void;
  vi.spyOn(h.client, "conflicts").mockImplementation((_project, request) =>
    request === "first"
      ? new Promise((done) => {
          resolve = done;
        })
      : Promise.resolve({ planVersion: 1, items: [] }),
  );
  const view = renderRequest(<Conflicts projectId={h.projectId} requestId="first" />, h);
  await waitFor(() => expect(resolve).toBeDefined());
  view.rerender(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <Conflicts projectId={h.projectId} requestId="second" />
      </StudioProvider>
    </LocaleProvider>,
  );
  resolve({
    planVersion: 1,
    items: [
      {
        id: "x",
        key: "REQ-X",
        title: "Old result",
        status: "queued",
        planVersion: 1,
        files: [],
        filesCount: 0,
        shared: [],
        dependsOn: null,
      },
    ],
  });
  await waitFor(() => expect(h.client.conflicts).toHaveBeenCalledWith(h.projectId, "second"));
  expect(screen.queryByText(/Old result/)).not.toBeInTheDocument();
});

it("keeps the plan decision enabled while showing conflicts", async () => {
  vi.stubGlobal(
    "ResizeObserver",
    class {
      observe() {}
      unobserve() {}
      disconnect() {}
    },
  );
  const h = createHarness();
  vi.spyOn(h.client, "conflicts").mockResolvedValue({
    planVersion: 2,
    items: [
      {
        id: "x",
        key: "REQ-X",
        title: "Overlapping plan",
        status: "queued",
        planVersion: 1,
        files: [["a", "a"]],
        filesCount: 1,
        shared: [],
        dependsOn: null,
      },
    ],
  });
  renderRequest(<ApprovalDetail id="AP-PLAN-1" />, h);
  expect(await screen.findByText(/Overlapping plan/)).toBeVisible();
  expect(screen.getByRole("button", { name: "Approve plan v2" })).toBeEnabled();
});
