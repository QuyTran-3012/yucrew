import { expect, it } from "vitest";
import { stopMessages } from "./bootstrap-status";

it("explains each worker stop in both languages", () => {
  for (const code of [
    "create_lost",
    "seed_lost",
    "repository_changed",
    "seed_conflict",
    "auth_failed",
    "target_refused",
    "branch_mismatch",
    "name_conflict",
    "credential_missing",
    "consent_changed",
  ] as const) {
    expect(stopMessages.en[code]).toMatch(/\./);
    expect(stopMessages.vi[code]).toMatch(/\./);
  }
});

it("explains every operation state in both languages", async () => {
  const { operationMessages } = await import("./bootstrap-status");
  for (const locale of ["en", "vi"] as const) {
    for (const state of ["notStarted", "intended", "confirmed", "failed", "unknown"] as const) {
      expect(operationMessages[locale][state].length).toBeGreaterThan(3);
    }
    expect(operationMessages[locale].unknown).toMatch(/\./);
  }
});

it.each(["done", "stopped"] as const)("stops polling after %s", async (status) => {
  const { render, act } = await import("@testing-library/react");
  const { vi } = await import("vitest");
  const { createHarness } = await import("@/lib/fixture/test-harness");
  const { LocaleProvider } = await import("@/lib/i18n/provider");
  const { StudioProvider } = await import("@/lib/studio-provider");
  const { BootstrapStatus } = await import("./bootstrap-status");
  vi.useFakeTimers();
  const h = createHarness();
  const read = vi.spyOn(h.client, "bootstrapIntent").mockResolvedValue({
    id: "a",
    status,
    target: { owner: "a", name: "b", branch: "main", visibility: "private" },
    operations: [],
    stopCode: null,
    repository: "none" as const,
  });
  const view = render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <BootstrapStatus id="a" onStart={() => {}} />
      </StudioProvider>
    </LocaleProvider>,
  );
  await act(async () => {
    await Promise.resolve();
    await vi.advanceTimersByTimeAsync(60000);
  });
  expect(read).toHaveBeenCalledTimes(1);
  view.unmount();
  vi.useRealTimers();
});

it("retries a failed read, keeps the last state and stops at 404", async () => {
  const { render, act, screen } = await import("@testing-library/react");
  const { vi } = await import("vitest");
  const { createHarness } = await import("@/lib/fixture/test-harness");
  const { LocaleProvider } = await import("@/lib/i18n/provider");
  const { StudioProvider } = await import("@/lib/studio-provider");
  const { BootstrapStatus } = await import("./bootstrap-status");
  vi.useFakeTimers();
  const h = createHarness();
  const read = vi
    .spyOn(h.client, "bootstrapIntent")
    .mockResolvedValueOnce({
      id: "a",
      status: "active",
      target: { owner: "a", name: "b", branch: "main", visibility: "private" },
      operations: [],
      stopCode: null,
      repository: "none" as const,
    })
    .mockRejectedValueOnce(new Error("response_lost"))
    .mockRejectedValue(new Error("not_found"));
  const view = render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <BootstrapStatus id="a" onStart={() => {}} />
      </StudioProvider>
    </LocaleProvider>,
  );
  await act(async () => {
    await Promise.resolve();
  });
  await act(async () => {
    await vi.advanceTimersByTimeAsync(3000);
  });
  expect(screen.getByText("Running")).toBeInTheDocument();
  expect(screen.getByText("Could not refresh, trying again.")).toBeInTheDocument();
  await act(async () => {
    await vi.advanceTimersByTimeAsync(6000);
  });
  expect(screen.getByText("This record does not exist.")).toBeInTheDocument();
  await act(async () => {
    await vi.advanceTimersByTimeAsync(60000);
  });
  expect(read).toHaveBeenCalledTimes(3);
  view.unmount();
  vi.useRealTimers();
});

it("links to stacks after project creation only when readable and shows a pending proposal", async () => {
  const { render, screen } = await import("@testing-library/react");
  const { vi } = await import("vitest");
  const { createHarness } = await import("@/lib/fixture/test-harness");
  const { LocaleProvider } = await import("@/lib/i18n/provider");
  const { StudioProvider } = await import("@/lib/studio-provider");
  const { BootstrapStatus } = await import("./bootstrap-status");
  const h = createHarness({ allProjects: true });
  vi.spyOn(h.client, "bootstrapIntent").mockResolvedValue({
    id: "a",
    status: "done",
    projectId: "fixture-reading",
    target: { owner: "a", name: "b", branch: "main", visibility: "private" },
    operations: [],
    stopCode: null,
    repository: "none",
  });
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <BootstrapStatus id="a" onStart={() => {}} />
      </StudioProvider>
    </LocaleProvider>,
  );
  expect(await screen.findByRole("link", { name: "Project stacks" })).toHaveAttribute(
    "href",
    "/projects/fixture-reading/library",
  );
  expect(screen.getByText("Stacks wait for confirmation.")).toBeInTheDocument();
});
