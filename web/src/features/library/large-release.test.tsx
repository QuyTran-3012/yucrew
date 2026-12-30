import { Component, type ReactNode } from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, it, vi } from "vitest";
import type { components } from "@/generated/api";
import { createHarness } from "@/lib/fixture/test-harness";
import { LocaleProvider } from "@/lib/i18n/provider";
import { StudioProvider } from "@/lib/studio-provider";
import { Library } from "./library";
import { LibraryStack, kinds } from "./stack";

async function largeClient() {
  const h = createHarness({ libraryOwner: true });
  const list = await h.client.libraryReleases();
  const policy = await h.client.libraryPolicy();
  if (list.kind !== "done" || policy.kind !== "done") throw Error("fixture");
  const original = await h.client.libraryRelease(list.value.items[0].digest);
  if (original.kind !== "done") throw Error("fixture");
  const base = original.value.value.items[0];
  const items: components["schemas"]["ItemView"][] = Array.from({ length: 500 }, (_, i) => ({
    ...base,
    id: `entry-${i}`,
    digest: i.toString(16).padStart(64, "0"),
    stack: "typescript",
    state: "usable",
    kind: i % 2 ? "rule" : "structure",
    content: `### Dữ liệu ${i}\nBODY_MARKER_${i}`,
  }));
  return {
    ...h.client,
    libraryPolicy: async () => ({
      kind: "done" as const,
      value: {
        ...policy.value,
        policy: {
          library_digest: original.value.value.digest,
          stages: [],
          cases_stacks: [],
          case_passages: 3,
          case_tokens: 2000,
        },
      },
    }),
    libraryRelease: async () => ({
      ...original,
      value: { ...original.value, value: { ...original.value.value, items } },
    }),
  };
}
function wrap(client: Awaited<ReturnType<typeof largeClient>>, child: ReactNode) {
  return (
    <LocaleProvider>
      <StudioProvider client={client}>{child}</StudioProvider>
    </LocaleProvider>
  );
}

it("keeps 500 entry bodies out of the grid and accent-free search, limiting results", async () => {
  const client = await largeClient();
  window.history.replaceState(null, "", "/library");
  const view = render(wrap(client, <Library />));
  await screen.findByRole("link", { name: "TypeScript" });
  expect(view.container.textContent).not.toContain("BODY_MARKER_");
  fireEvent.change(screen.getByRole("searchbox", { name: "Search library" }), {
    target: { value: "du lieu" },
  });
  expect(screen.getByText("Results: 500")).toBeInTheDocument();
  const results = screen.getAllByRole("link", { name: /^Dữ liệu \d+$/ });
  expect(results).toHaveLength(50);
  expect(results[0]).toHaveAttribute("href", "/library/typescript?tab=overview#entry-0");
  expect(results[1]).toHaveAttribute("href", "/library/typescript?tab=rules#entry-1");
  expect(view.container.textContent).not.toContain("BODY_MARKER_");
  fireEvent.change(screen.getByRole("searchbox", { name: "Search library" }), {
    target: { value: "entry-499" },
  });
  expect(screen.getByText("Results: 1")).toBeInTheDocument();
  expect(screen.getByRole("link", { name: "Dữ liệu 499" })).toBeInTheDocument();
  fireEvent.change(screen.getByRole("searchbox", { name: "Search library" }), {
    target: { value: "body_marker_498" },
  });
  expect(screen.getByText("Results: 1")).toBeInTheDocument();
  expect(screen.getByRole("link", { name: "Dữ liệu 498" })).toBeInTheDocument();
});

it("renders bodies only for the open tab in a 500-entry release", async () => {
  const client = await largeClient();
  window.history.replaceState(null, "", "/library/typescript");
  const view = render(wrap(client, <LibraryStack stack="typescript" />));
  await screen.findByRole("tab", { name: "Rules" });
  expect(view.container.querySelectorAll("article")).toHaveLength(250);
  expect(screen.getByText("BODY_MARKER_0")).toBeInTheDocument();
  expect(screen.queryByText("BODY_MARKER_1")).not.toBeInTheDocument();
  const user = userEvent.setup();
  await user.click(screen.getByRole("tab", { name: "Rules" }));
  expect(view.container.querySelectorAll("article")).toHaveLength(250);
  expect(screen.getByText("BODY_MARKER_1")).toBeInTheDocument();
  expect(screen.queryByText("BODY_MARKER_0")).not.toBeInTheDocument();
  await user.click(screen.getByRole("tab", { name: "Sample files" }));
  expect(view.container.querySelectorAll("article")).toHaveLength(0);
});

it("maps each library kind to exactly one tab", () => {
  expect(kinds).toEqual({
    rule: "rules",
    review: "rules",
    syntax: "rules",
    structure: "overview",
    check: "checks",
    case: "checks",
    file_template: "samples",
    test_template: "samples",
  });
});

it("moves and selects tabs with arrow keys", async () => {
  const client = await largeClient();
  window.history.replaceState(null, "", "/library/typescript");
  render(wrap(client, <LibraryStack stack="typescript" />));
  const overview = await screen.findByRole("tab", { name: "Overview" });
  overview.focus();
  const user = userEvent.setup();
  await user.keyboard("{ArrowRight}");
  await waitFor(() => expect(screen.getByRole("tab", { name: "Rules" })).toHaveFocus());
  expect(screen.getByRole("tab", { name: "Rules" })).toHaveAttribute("aria-selected", "true");
  expect(window.location.search).toContain("tab=rules");
});

class NotFoundBoundary extends Component<{ children: ReactNode }, { error: Error | null }> {
  state = { error: null as Error | null };
  static getDerivedStateFromError(error: Error) {
    return { error };
  }
  render() {
    return this.state.error ? <p role="alert">{this.state.error.message}</p> : this.props.children;
  }
}
it("invokes the app not-found boundary for an unknown stack", async () => {
  const client = await largeClient();
  const log = vi.spyOn(console, "error").mockImplementation(() => {});
  window.history.replaceState(null, "", "/library/unknown");
  render(
    wrap(
      client,
      <NotFoundBoundary>
        <LibraryStack stack="unknown" />
      </NotFoundBoundary>,
    ),
  );
  expect(await screen.findByRole("alert")).toHaveTextContent("NEXT_HTTP_ERROR_FALLBACK;404");
  log.mockRestore();
});

it("places every kind in its mapped tab and nowhere else", async () => {
  const client = await largeClient();
  const release = await client.libraryRelease();
  const entries = (Object.keys(kinds) as (keyof typeof kinds)[]).map((kind, index) => ({
    ...release.value.value.items[index],
    id: `kind-${kind}`,
    kind,
  }));
  const typed = {
    ...client,
    libraryRelease: async () => ({
      ...release,
      value: { ...release.value, value: { ...release.value.value, items: entries } },
    }),
  };
  window.history.replaceState(null, "", "/library/typescript");
  const view = render(wrap(typed, <LibraryStack stack="typescript" />));
  await screen.findByRole("tab", { name: "Overview" });
  const user = userEvent.setup();
  for (const [tab, label] of [
    ["overview", "Overview"],
    ["rules", "Rules"],
    ["samples", "Sample files"],
    ["checks", "Checks and cases"],
  ] as const) {
    await user.click(screen.getByRole("tab", { name: label }));
    for (const entry of entries) {
      const node = view.container.querySelector(`[id="${entry.id}"]`);
      expect(Boolean(node), `${entry.kind} in ${tab}`).toBe(kinds[entry.kind] === tab);
    }
  }
});

it("finds a stack by its display name as well as finding entries", async () => {
  const client = await largeClient();
  window.history.replaceState(null, "", "/library");
  render(wrap(client, <Library />));
  await screen.findByRole("link", { name: "TypeScript" });
  fireEvent.change(screen.getByRole("searchbox", { name: "Search library" }), {
    target: { value: "typescript" },
  });
  expect(screen.getByRole("link", { name: "TypeScript" })).toHaveAttribute("href", "/library/typescript");
});

it("allows long stack names to wrap in the grid and stack heading", async () => {
  const client = await largeClient();
  const release = await client.libraryRelease();
  const name = "technology".repeat(25);
  const typed = {
    ...client,
    libraryRelease: async () => ({
      ...release,
      value: {
        ...release.value,
        value: { ...release.value.value, stacks: [{ id: name, supports: { [name]: "1" } }], items: [] },
      },
    }),
  };
  window.history.replaceState(null, "", "/library");
  const view = render(wrap(typed, <Library />));
  const link = await screen.findByRole("link", { name });
  expect(link.closest("article")).toHaveClass("wrap-anywhere");
  view.unmount();
  window.history.replaceState(null, "", `/library/${name}`);
  render(wrap(typed, <LibraryStack stack={name} />));
  const heading = await screen.findByRole("heading", { name });
  expect(heading.parentElement?.parentElement?.parentElement).toHaveClass("[&_h1]:wrap-anywhere");
});

it("shows not found for shared rules when the release has none", async () => {
  const client = await largeClient();
  const log = vi.spyOn(console, "error").mockImplementation(() => {});
  window.history.replaceState(null, "", "/library/foundation");
  render(
    wrap(
      client,
      <NotFoundBoundary>
        <LibraryStack stack="foundation" />
      </NotFoundBoundary>,
    ),
  );
  expect(await screen.findByRole("alert")).toHaveTextContent("NEXT_HTTP_ERROR_FALLBACK;404");
  log.mockRestore();
});
