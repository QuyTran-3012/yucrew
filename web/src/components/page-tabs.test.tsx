import { act, fireEvent, render, screen } from "@testing-library/react";
import { beforeEach, expect, it } from "vitest";
import { PageTabs } from "./page-tabs";

const page = () => (
  <>
    <a href="#checks">Go to checks</a>
    <PageTabs
      label="Parts"
      tabs={[
        { id: "overview", label: "Overview", content: <input aria-label="Note" /> },
        {
          id: "evidence",
          label: "Evidence",
          anchors: ["checks"],
          attention: { count: 2, label: "failed" },
          content: (
            <section id="checks" tabIndex={-1}>
              Checks
            </section>
          ),
        },
      ]}
    />
  </>
);
const tab = (name: RegExp) => screen.getByRole("tab", { name });
// Radix chọn tab ở mousedown.
const choose = (name: RegExp) => fireEvent.mouseDown(tab(name), { button: 0 });

beforeEach(() => window.history.replaceState(null, "", "/page?project=a"));

it("keeps the open tab in the address together with the other values", () => {
  render(page());
  expect(tab(/Overview/)).toHaveAttribute("aria-selected", "true");
  choose(/Evidence/);
  expect(tab(/Evidence 2 failed/)).toHaveAttribute("aria-selected", "true");
  expect(window.location.search).toBe("?project=a&tab=evidence");
  choose(/Overview/);
  expect(window.location.search).toBe("?project=a");
});

it("opens the tab of the address, and follows the Back button", () => {
  window.history.replaceState(null, "", "/page?tab=evidence");
  render(page());
  expect(tab(/Evidence/)).toHaveAttribute("aria-selected", "true");
  act(() => {
    window.history.replaceState(null, "", "/page?tab=unknown");
    window.dispatchEvent(new PopStateEvent("popstate"));
  });
  expect(tab(/Overview/)).toHaveAttribute("aria-selected", "true");
});

it("opens the tab that holds the target of a link and moves focus there", () => {
  window.history.replaceState(null, "", "/page#checks");
  render(page());
  expect(tab(/Evidence/)).toHaveAttribute("aria-selected", "true");
  choose(/Overview/);
  fireEvent.click(screen.getByRole("link", { name: "Go to checks" }));
  expect(tab(/Evidence/)).toHaveAttribute("aria-selected", "true");
  expect(document.activeElement).toHaveAttribute("id", "checks");
});

it("keeps what was typed when another tab is opened", () => {
  render(page());
  fireEvent.change(screen.getByLabelText("Note"), { target: { value: "draft" } });
  choose(/Evidence/);
  choose(/Overview/);
  expect(screen.getByLabelText("Note")).toHaveValue("draft");
});

it("opens a tab on request of a button elsewhere on the page, each time", () => {
  const tabs = [
    { id: "a", label: "First", content: "one" },
    { id: "b", label: "Second", content: "two" },
  ];
  const { rerender } = render(<PageTabs label="Parts" tabs={tabs} />);
  rerender(<PageTabs label="Parts" tabs={tabs} request={{ tab: "b", serial: 1 }} />);
  expect(tab(/Second/)).toHaveAttribute("aria-selected", "true");
  choose(/First/);
  expect(tab(/First/)).toHaveAttribute("aria-selected", "true");
  rerender(<PageTabs label="Parts" tabs={tabs} request={{ tab: "b", serial: 2 }} />);
  expect(tab(/Second/)).toHaveAttribute("aria-selected", "true");
});

it("includes the visible badge text in the accessible tab name", () => {
  render(page());
  const badgeTab = tab(/Evidence/);
  expect(badgeTab).toHaveAccessibleName("Evidence 2 failed");
  expect(badgeTab.textContent?.replace(/\s+/g, " ").trim()).toBe("Evidence 2");
});
