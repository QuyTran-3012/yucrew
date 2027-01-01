import { render, screen, waitFor } from "@testing-library/react";
import { beforeAll, expect, it, vi } from "vitest";
import { StudioProvider } from "@/lib/studio-provider";
import { LocaleProvider } from "@/lib/i18n/provider";
import { createHarness } from "@/lib/fixture/test-harness";
import { ApprovalDetail } from "@/features/approvals/approval-detail";

beforeAll(() =>
  vi.stubGlobal(
    "ResizeObserver",
    class {
      observe() {}
      unobserve() {}
      disconnect() {}
    },
  ),
);

it.each(["en", "vi"] as const)("connects the plan page to both saved diagrams in %s", async (locale) => {
  localStorage.setItem("aegisflow.locale", locale);
  const h = createHarness({ scenario: "outside-stack" });
  const draw = vi.spyOn(h.client, "designDiagram");
  const { container } = render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <ApprovalDetail id="AP-PLAN-1" />
      </StudioProvider>
    </LocaleProvider>,
  );
  await waitFor(() => expect(container.querySelectorAll("iframe[sandbox]")).toHaveLength(2));
  const snapshot = await h.client.snapshot(h.projectId);
  const design = snapshot.artifacts.find((item) => item.content.kind === "system_design")!;
  for (const kind of ["architecture", "erd"])
    expect(draw).toHaveBeenCalledWith(h.projectId, design.data.id, kind, locale);
  expect(screen.getByRole("heading", { name: "Order page" })).toBeVisible();
  expect(screen.getAllByText("orders", { exact: true }).length).toBeGreaterThan(0);
});

it("keeps the design list and approval page available when the renderer fails", async () => {
  localStorage.setItem("aegisflow.locale", "en");
  const h = createHarness({ scenario: "outside-stack" });
  vi.spyOn(h.client, "designDiagram").mockRejectedValue(new Error("diagram_too_large"));
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <ApprovalDetail id="AP-PLAN-1" />
      </StudioProvider>
    </LocaleProvider>,
  );
  expect(await screen.findAllByText(/The diagram exceeds the rendering limit/)).toHaveLength(2);
  expect(screen.getByRole("heading", { name: "Order page" })).toBeVisible();
  expect(screen.getByRole("button", { name: /Approve plan/ })).toBeVisible();
});
