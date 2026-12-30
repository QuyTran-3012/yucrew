import { Component, type ReactNode } from "react";
import { render, screen } from "@testing-library/react";
import { it, expect, vi } from "vitest";
import { createHarness } from "@/lib/fixture/test-harness";
import { LocaleProvider } from "@/lib/i18n/provider";
import { StudioProvider } from "@/lib/studio-provider";
import { Library } from "./library";
import { Binding } from "./binding";
class Boundary extends Component<{ children: ReactNode }, { failed: boolean }> {
  state = { failed: false };
  static getDerivedStateFromError() {
    return { failed: true };
  }
  render() {
    return this.state.failed ? <p>Not found</p> : this.props.children;
  }
}
it.each([
  ["en", "You do not have access to Library."],
  ["vi", "Bạn không có quyền xem Library."],
])("explains denied access at the Library address in %s", async (locale, message) => {
  localStorage.setItem("aegisflow.locale", locale);
  const h = createHarness({ libraryOwner: false });
  window.history.replaceState(null, "", "/library?release=missing");
  render(
    <Boundary>
      <LocaleProvider>
        <StudioProvider client={h.client}>
          <Library />
        </StudioProvider>
      </LocaleProvider>
    </Boundary>,
  );
  expect(await screen.findByRole("alert")).toHaveTextContent(message);
  expect(screen.getByRole("heading", { name: "Library" })).toBeVisible();
  localStorage.clear();
});

it("shows the application not found for the stacks of a project that cannot be read", async () => {
  const error = vi.spyOn(console, "error").mockImplementation(() => {});
  const h = createHarness();
  vi.spyOn(h.client, "projectLibrary").mockResolvedValue({ kind: "not_found" });
  render(
    <Boundary>
      <LocaleProvider>
        <StudioProvider client={h.client}>
          <Binding projectId="missing" />
        </StudioProvider>
      </LocaleProvider>
    </Boundary>,
  );
  expect(await screen.findByText("Not found")).toBeTruthy();
  error.mockRestore();
});
