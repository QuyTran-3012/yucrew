import { fireEvent, render, screen } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { useStudio } from "@/lib/studio-provider";
import { createHarness } from "@/lib/fixture/test-harness";
import ConsoleLayout from "./layout";
vi.mock("next/navigation", () => ({
  usePathname: () => "/overview",
  useRouter: () => ({ replace: vi.fn() }),
}));
vi.mock("@/lib/studio-provider", () => ({
  StudioProvider: ({ children }: { children: React.ReactNode }) => children,
  useStudio: vi.fn(),
}));
it("offers every readable project and switches through the provider", async () => {
  const h = createHarness({ allProjects: true });
  const setProject = vi.fn();
  vi.mocked(useStudio).mockReturnValue({
    client: h.client,
    snapshot: await h.client.snapshot(h.projectId),
    projectId: h.projectId,
    projects: await h.client.listProjects(),
    status: "ready",
    lastSyncedAt: null,
    setProject,
    refresh: async () => {},
  });
  render(
    <ConsoleLayout>
      <p>Content</p>
    </ConsoleLayout>,
  );
  const select = screen.getByRole("combobox", { name: "Project" });
  expect(screen.getByRole("option", { name: "Notes" })).toBeVisible();
  expect(screen.getByRole("option", { name: "Agent Kit" })).toBeVisible();
  fireEvent.change(select, { target: { value: h.foreignProjectId } });
  expect(setProject).toHaveBeenCalledWith(h.foreignProjectId);
});
it("rejects an invalid data source", () => {
  const previous = process.env.YUCREW_DATA_SOURCE;
  process.env.YUCREW_DATA_SOURCE = "invalid";
  expect(() => ConsoleLayout({ children: null })).toThrow("invalid_data_source");
  if (previous === undefined) delete process.env.YUCREW_DATA_SOURCE;
  else process.env.YUCREW_DATA_SOURCE = previous;
});
it("shows the simulated badge when the snapshot says so", async () => {
  const h = createHarness();
  const snapshot = await h.client.snapshot(h.projectId);
  snapshot.simulated = true;
  const client = { ...h.client, simulation: undefined };
  vi.mocked(useStudio).mockReturnValue({
    client,
    snapshot,
    projectId: h.projectId,
    projects: await h.client.listProjects(),
    status: "ready",
    lastSyncedAt: null,
    setProject: vi.fn(),
    refresh: async () => {},
  });
  render(
    <ConsoleLayout>
      <p>Content</p>
    </ConsoleLayout>,
  );
  expect(screen.getByText("Simulated")).toBeVisible();
});
it("retries library access on focus after a transient failure without repeating on render", async () => {
  const h = createHarness({ libraryOwner: true });
  const libraryReleases = vi
    .fn()
    .mockResolvedValueOnce({ kind: "unavailable", code: "read_error" })
    .mockImplementation(() => h.client.libraryReleases());
  const client = { ...h.client, libraryReleases };
  vi.mocked(useStudio).mockReturnValue({
    client,
    snapshot: null,
    projectId: h.projectId,
    projects: [],
    status: "ready",
    lastSyncedAt: null,
    setProject: vi.fn(),
    refresh: async () => {},
  });
  const view = render(
    <ConsoleLayout>
      <p>Content</p>
    </ConsoleLayout>,
  );
  const { waitFor } = await import("@testing-library/react");
  await waitFor(() => expect(libraryReleases).toHaveBeenCalledTimes(1));
  expect(screen.getByRole("link", { name: "Library" })).toBeVisible();
  view.rerender(
    <ConsoleLayout>
      <p>Content updated</p>
    </ConsoleLayout>,
  );
  expect(libraryReleases).toHaveBeenCalledTimes(1);
  fireEvent.focus(window);
  await waitFor(() => expect(libraryReleases).toHaveBeenCalledTimes(2));
  expect(screen.getByRole("link", { name: "Library" })).toBeVisible();
  fireEvent.focus(window);
  expect(libraryReleases).toHaveBeenCalledTimes(2);
});
