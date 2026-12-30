import { render, screen, waitFor } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { createHarness } from "@/lib/fixture/test-harness";
import { LocaleProvider } from "@/lib/i18n/provider";
import { StudioProvider } from "@/lib/studio-provider";
import { BindingLink } from "./binding-link";

it.each(["not_found", "not_allowed"] as const)("hides a link after %s", async (kind) => {
  const h = createHarness();
  const read = vi.spyOn(h.client, "projectLibrary").mockResolvedValue({ kind });
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <BindingLink projectId={h.projectId} />
      </StudioProvider>
    </LocaleProvider>,
  );
  await waitFor(() => expect(read).toHaveBeenCalled());
  expect(screen.queryByRole("link", { name: "Project stacks" })).not.toBeInTheDocument();
});
