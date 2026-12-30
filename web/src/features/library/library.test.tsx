import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { createHarness } from "@/lib/fixture/test-harness";
import { LocaleProvider } from "@/lib/i18n/provider";
import { StudioProvider } from "@/lib/studio-provider";
import { Library } from "./library";

describe("Library", () => {
  it("loads releases from the fixture", async () => {
    window.history.replaceState(null, "", "/library");
    const { client } = createHarness({ libraryOwner: true });
    render(
      <LocaleProvider>
        <StudioProvider client={client}>
          <Library />
        </StudioProvider>
      </LocaleProvider>,
    );
    expect(await screen.findByRole("heading", { name: "Library" })).toBeTruthy();
    expect(await screen.findByText("r51")).toBeTruthy();
  });
});

it("keeps withdrawn text and sources out of the DOM", async () => {
  const harness = createHarness({ libraryOwner: true });
  const result = await harness.client.libraryReleases();
  if (result.kind !== "done") throw new Error("fixture");
  const release = result.value.items[0].digest;
  const original = await harness.client.libraryRelease(release);
  if (original.kind !== "done") throw new Error("fixture");
  const item = {
    ...original.value.value.items[0],
    state: "revoked_rights" as const,
    content: "hidden-rights-content",
    sources: [{ ...original.value.value.items[0].sources![0], path: "hidden-rights-source" }],
  };
  const client = {
    ...harness.client,
    libraryRelease: async () => ({
      kind: "done" as const,
      value: { ...original.value, value: { ...original.value.value, items: [item] } },
    }),
  };
  window.history.replaceState(null, "", `/library?release=${release}&stack=typescript&item=${item.id}`);
  render(
    <LocaleProvider>
      <StudioProvider client={client}>
        <Library />
      </StudioProvider>
    </LocaleProvider>,
  );
  expect(await screen.findByText(/Content and sources are hidden/)).toBeTruthy();
  expect(document.body.innerHTML).not.toContain("hidden-rights-content");
  expect(document.body.innerHTML).not.toContain("hidden-rights-source");
});

it("renders hostile markup as text", async () => {
  const harness = createHarness({ libraryOwner: true });
  const list = await harness.client.libraryReleases();
  if (list.kind !== "done") throw new Error("fixture");
  const digest = list.value.items[0].digest;
  const original = await harness.client.libraryRelease(digest);
  if (original.kind !== "done") throw new Error("fixture");
  const item = { ...original.value.value.items[0], content: '<script>bad()</script><img onerror="bad()">' };
  const client = {
    ...harness.client,
    libraryRelease: async () => ({
      kind: "done" as const,
      value: { ...original.value, value: { ...original.value.value, items: [item] } },
    }),
  };
  window.history.replaceState(null, "", `/library?release=${digest}&stack=typescript&item=${item.id}`);
  render(
    <LocaleProvider>
      <StudioProvider client={client}>
        <Library />
      </StudioProvider>
    </LocaleProvider>,
  );
  expect(await screen.findByText(item.content)).toBeTruthy();
  expect(document.querySelector("img[onerror]")).toBeNull();
  expect(document.querySelector("script")).toBeNull();
});

it("shows release facts in a table and opens the first populated tab", async () => {
  window.history.replaceState(null, "", "/library");
  const { client } = createHarness({ libraryOwner: true });
  render(
    <LocaleProvider>
      <StudioProvider client={client}>
        <Library />
      </StudioProvider>
    </LocaleProvider>,
  );
  const { fireEvent } = await import("@testing-library/react");
  fireEvent.click(await screen.findByText("Releases", { selector: "summary" }));
  expect(await screen.findByRole("columnheader", { name: "Version" })).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "r51" }));
  expect(await screen.findByRole("tab", { name: "TypeScript", selected: true })).toBeTruthy();
  expect(screen.getByText("Biên JSON")).toBeTruthy();
});

it("refreshes a changed release on focus and preserves selection", async () => {
  const { fireEvent } = await import("@testing-library/react");
  const harness = createHarness({ libraryOwner: true });
  const list = await harness.client.libraryReleases();
  if (list.kind !== "done") throw Error("fixture");
  const digest = list.value.items[0].digest;
  const initial = await harness.client.libraryRelease(digest);
  if (initial.kind !== "done") throw Error("fixture");
  let changed = false;
  const client = {
    ...harness.client,
    libraryRelease: async () =>
      changed
        ? { ...initial, value: { etag: "new", value: { ...initial.value.value, version: "updated" } } }
        : initial,
  };
  window.history.replaceState(null, "", `/library?release=${digest}&stack=typescript&item=shared-rule`);
  render(
    <LocaleProvider>
      <StudioProvider client={client}>
        <Library />
      </StudioProvider>
    </LocaleProvider>,
  );
  await screen.findByRole("heading", { name: "r51" });
  changed = true;
  fireEvent.focus(window);
  expect(await screen.findByRole("heading", { name: "updated" })).toBeTruthy();
  expect(screen.getByRole("tab", { name: "TypeScript", selected: true })).toBeTruthy();
  expect(window.location.search).toContain("item=shared-rule");
});

it("shows a way back when an opened release disappears", async () => {
  const { fireEvent } = await import("@testing-library/react");
  const harness = createHarness({ libraryOwner: true });
  const list = await harness.client.libraryReleases();
  if (list.kind !== "done") throw Error("fixture");
  const digest = list.value.items[0].digest;
  let gone = false;
  const client = {
    ...harness.client,
    libraryRelease: async (id: string) =>
      gone ? { kind: "not_found" as const } : harness.client.libraryRelease(id),
  };
  window.history.replaceState(null, "", `/library?release=${digest}`);
  render(
    <LocaleProvider>
      <StudioProvider client={client}>
        <Library />
      </StudioProvider>
    </LocaleProvider>,
  );
  await screen.findByRole("heading", { name: "r51" });
  gone = true;
  fireEvent.focus(window);
  expect(await screen.findByText("This release is no longer available.")).toBeTruthy();
  expect(screen.getByRole("button", { name: "Back to releases" })).toBeTruthy();
});

it("pages through releases and returns to the first page", async () => {
  const { fireEvent, waitFor } = await import("@testing-library/react");
  window.history.replaceState(null, "", "/library");
  const { client } = createHarness({ libraryOwner: true });
  render(
    <LocaleProvider>
      <StudioProvider client={client}>
        <Library />
      </StudioProvider>
    </LocaleProvider>,
  );
  await screen.findByRole("button", { name: "r51" });
  fireEvent.click(screen.getByRole("button", { name: "Next" }));
  expect(await screen.findByRole("button", { name: "r1" })).toBeTruthy();
  expect(screen.getByText("Page: 2")).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Previous" }));
  await waitFor(() => expect(screen.getByRole("button", { name: "r51" })).toBeTruthy());
});

it("keeps the last release visible when refresh fails and retries", async () => {
  const { fireEvent } = await import("@testing-library/react");
  const h = createHarness({ libraryOwner: true });
  const list = await h.client.libraryReleases();
  if (list.kind !== "done") throw Error("fixture");
  const digest = list.value.items[0].digest;
  let failed = false;
  const client = {
    ...h.client,
    libraryRelease: async (id: string) =>
      failed ? { kind: "unavailable" as const, code: "read_error" as const } : h.client.libraryRelease(id),
  };
  window.history.replaceState(null, "", `/library?release=${digest}`);
  render(
    <LocaleProvider>
      <StudioProvider client={client}>
        <Library />
      </StudioProvider>
    </LocaleProvider>,
  );
  await screen.findByRole("heading", { name: "r51" });
  failed = true;
  fireEvent.focus(window);
  expect(await screen.findByText(/Could not refresh/)).toBeTruthy();
  expect(screen.getByRole("heading", { name: "r51" })).toBeTruthy();
  failed = false;
  fireEvent.click(screen.getByRole("button", { name: "Retry" }));
  const { waitFor } = await import("@testing-library/react");
  await waitFor(() => expect(screen.queryByText(/Could not refresh/)).toBeNull());
});

it("ignores an older release response after navigation", async () => {
  const { fireEvent, act } = await import("@testing-library/react");
  const h = createHarness({ libraryOwner: true });
  const list = await h.client.libraryReleases();
  if (list.kind !== "done") throw Error("fixture");
  const [a, b] = list.value.items;
  const first = await h.client.libraryRelease(a.digest);
  const second = await h.client.libraryRelease(b.digest);
  let resolveFirst!: (value: typeof first) => void;
  const pending = new Promise<typeof first>((resolve) => {
    resolveFirst = resolve;
  });
  const client = {
    ...h.client,
    libraryRelease: (id: string) => (id === a.digest ? pending : Promise.resolve(second)),
  };
  window.history.replaceState(null, "", `/library?release=${a.digest}`);
  render(
    <LocaleProvider>
      <StudioProvider client={client}>
        <Library />
      </StudioProvider>
    </LocaleProvider>,
  );
  window.history.pushState(null, "", `/library?release=${b.digest}`);
  fireEvent.popState(window);
  expect(await screen.findByRole("heading", { name: b.version })).toBeTruthy();
  await act(async () => resolveFirst(first));
  expect(screen.getByRole("heading", { name: b.version })).toBeTruthy();
  expect(screen.queryByRole("heading", { name: a.version })).toBeNull();
});

it("keeps the address for filters and selected item across back and reload", async () => {
  const { fireEvent, waitFor } = await import("@testing-library/react");
  const h = createHarness({ libraryOwner: true });
  const list = await h.client.libraryReleases();
  if (list.kind !== "done") throw Error("fixture");
  const digest = list.value.items[0].digest;
  window.history.replaceState(null, "", `/library?release=${digest}&stack=typescript`);
  const view = render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <Library />
      </StudioProvider>
    </LocaleProvider>,
  );
  await screen.findByLabelText("Kind");
  for (const tab of screen.getAllByRole("tab")) {
    expect(document.getElementById(tab.getAttribute("aria-controls") ?? "")).toHaveAttribute(
      "role",
      "tabpanel",
    );
  }
  fireEvent.change(await screen.findByLabelText("Kind"), { target: { value: "rule" } });
  fireEvent.click(screen.getByRole("button", { name: /Biên JSON/ }));
  expect(window.location.search).toContain("kind=rule");
  expect(window.location.search).toContain("item=shared-rule");
  view.unmount();
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <Library />
      </StudioProvider>
    </LocaleProvider>,
  );
  expect(await screen.findByRole("button", { name: /Biên JSON/, pressed: true })).toBeTruthy();
  fireEvent.mouseDown(screen.getByRole("tab", { name: "React" }), { button: 0 });
  expect(await screen.findByRole("tab", { name: "React", selected: true })).toBeTruthy();
  window.history.back();
  await waitFor(() => expect(screen.getByRole("button", { name: /Biên JSON/, pressed: true })).toBeTruthy());
});

it("shows loading, empty, error and retry", async () => {
  const { fireEvent } = await import("@testing-library/react");
  const h = createHarness({ libraryOwner: true });
  let resolve!: (value: Awaited<ReturnType<typeof h.client.libraryReleases>>) => void;
  let attempt = 0;
  const client = {
    ...h.client,
    libraryReleases: () =>
      ++attempt === 1
        ? new Promise<Awaited<ReturnType<typeof h.client.libraryReleases>>>((r) => {
            resolve = r;
          })
        : Promise.resolve({ kind: "done" as const, value: { items: [], nextCursor: null } }),
  };
  window.history.replaceState(null, "", "/library");
  render(
    <LocaleProvider>
      <StudioProvider client={client}>
        <Library />
      </StudioProvider>
    </LocaleProvider>,
  );
  expect(await screen.findByRole("status")).toHaveTextContent("Loading");
  const { act, waitFor } = await import("@testing-library/react");
  await waitFor(() => expect(resolve).toBeTypeOf("function"));
  await act(async () => resolve({ kind: "unavailable", code: "read_error" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("Could not load");
  fireEvent.click(screen.getByRole("button", { name: "Retry" }));
  expect(await screen.findByText("No releases yet.")).toBeTruthy();
});

it("renders Vietnamese labels for the library", async () => {
  localStorage.setItem("aegisflow.locale", "vi");
  window.dispatchEvent(new Event("storage"));
  window.history.replaceState(null, "", "/library");
  const { client } = createHarness({ libraryOwner: true });
  render(
    <LocaleProvider>
      <StudioProvider client={client}>
        <Library />
      </StudioProvider>
    </LocaleProvider>,
  );
  expect(await screen.findByRole("heading", { name: "Library" })).toBeTruthy();
  const { fireEvent } = await import("@testing-library/react");
  fireEvent.click(await screen.findByText("Các bản phát hành", { selector: "summary" }));
  expect(await screen.findByRole("columnheader", { name: "Phiên bản" })).toBeTruthy();
  localStorage.removeItem("aegisflow.locale");
  window.dispatchEvent(new Event("storage"));
});

it("labels every item state", async () => {
  const h = createHarness({ libraryOwner: true });
  const list = await h.client.libraryReleases();
  if (list.kind !== "done") throw Error("fixture");
  const digest = list.value.items[0].digest;
  const original = await h.client.libraryRelease(digest);
  if (original.kind !== "done") throw Error("fixture");
  const states = ["usable", "unproven", "revoked_rights", "revoked_outdated"] as const;
  const items = states.map((state, i) => ({ ...original.value.value.items[i], id: `state-${i}`, state }));
  const client = {
    ...h.client,
    libraryRelease: async () => ({
      ...original,
      value: { ...original.value, value: { ...original.value.value, items } },
    }),
  };
  window.history.replaceState(null, "", `/library?release=${digest}&stack=typescript`);
  render(
    <LocaleProvider>
      <StudioProvider client={client}>
        <Library />
      </StudioProvider>
    </LocaleProvider>,
  );
  for (const name of ["Usable", "Not verified", "Rights withdrawn", "Outdated"])
    expect(await screen.findByRole("button", { name: new RegExp(name) })).toBeTruthy();
});

it("refreshes on the visible thirty second interval", async () => {
  const { vi } = await import("vitest");
  const { act } = await import("@testing-library/react");
  const spy = vi.spyOn(window, "setInterval");
  const h = createHarness({ libraryOwner: true });
  const list = await h.client.libraryReleases();
  if (list.kind !== "done") throw Error("fixture");
  const digest = list.value.items[0].digest;
  let calls = 0;
  const client = {
    ...h.client,
    libraryRelease: (id: string) => {
      calls++;
      return h.client.libraryRelease(id);
    },
  };
  window.history.replaceState(null, "", `/library?release=${digest}`);
  render(
    <LocaleProvider>
      <StudioProvider client={client}>
        <Library />
      </StudioProvider>
    </LocaleProvider>,
  );
  await screen.findByRole("heading", { name: "r51" });
  const timer = spy.mock.calls.find((args) => args[1] === 30000)?.[0];
  expect(timer).toBeTypeOf("function");
  await act(async () => {
    (timer as () => void)();
  });
  expect(calls).toBe(2);
  spy.mockRestore();
});

it("returns to the preceding list page after opening and leaving a release", async () => {
  const { fireEvent } = await import("@testing-library/react");
  window.history.replaceState(null, "", "/library");
  const { client } = createHarness({ libraryOwner: true });
  render(
    <LocaleProvider>
      <StudioProvider client={client}>
        <Library />
      </StudioProvider>
    </LocaleProvider>,
  );
  await screen.findByRole("button", { name: "Next" });
  fireEvent.click(screen.getByRole("button", { name: "Next" }));
  fireEvent.click(await screen.findByRole("button", { name: "r1" }));
  fireEvent.click(await screen.findByRole("button", { name: "Back to releases" }));
  await screen.findByRole("button", { name: "r1" });
  fireEvent.click(screen.getByRole("button", { name: "Previous" }));
  expect(await screen.findByRole("button", { name: "r51" })).toBeTruthy();
});

it("opens a direct release link without loading the list first", async () => {
  const { client } = createHarness({ libraryOwner: true });
  const first = await client.libraryReleases();
  if (first.kind !== "done") throw Error("seed");
  window.history.replaceState(null, "", `/library?release=${first.value.items[0].digest}`);
  const asked: (string | undefined)[] = [];
  const watched = {
    ...client,
    libraryReleases: (cursor?: string) => {
      asked.push(cursor);
      return client.libraryReleases(cursor);
    },
  };
  render(
    <LocaleProvider>
      <StudioProvider client={watched}>
        <Library />
      </StudioProvider>
    </LocaleProvider>,
  );
  expect(await screen.findByText("Choose an item to read it.")).toBeVisible();
  expect(asked).toEqual([]);
});

it("opens the tab of an item that a link names without its stack", async () => {
  const { client } = createHarness({ libraryOwner: true });
  const releases = await client.libraryReleases();
  if (releases.kind !== "done") throw Error("seed");
  const found = await client.libraryRelease(releases.value.items[0].digest);
  if (found.kind !== "done") throw Error("seed");
  const item = found.value.value.items.findLast((i) => i.state === "usable")!;
  const other = found.value.value.items.map((i) => ({ ...i, stack: i.id === item.id ? "nodejs" : i.stack }));
  const linked = {
    ...client,
    libraryRelease: async () => ({
      ...found,
      value: { ...found.value, value: { ...found.value.value, items: other } },
    }),
  };
  window.history.replaceState(null, "", `/library?release=${found.value.value.digest}&item=${item.id}`);
  render(
    <LocaleProvider>
      <StudioProvider client={linked}>
        <Library />
      </StudioProvider>
    </LocaleProvider>,
  );
  expect(await screen.findByRole("tab", { name: "Node.js" })).toHaveAttribute("aria-selected", "true");
  expect(screen.getByRole("button", { pressed: true })).toHaveTextContent(item.id);
});

it("shows the active library summary and a link to knowledge", async () => {
  window.history.replaceState(null, "", "/library");
  const { client } = createHarness({ libraryOwner: true });
  render(
    <LocaleProvider>
      <StudioProvider client={client}>
        <Library />
      </StudioProvider>
    </LocaleProvider>,
  );
  expect(await screen.findByRole("link", { name: /Knowledge & rules/ })).toBeTruthy();
  expect(await screen.findByRole("searchbox", { name: /Search library/ })).toBeTruthy();
});

it("shows shared rules from the release in use", async () => {
  window.history.replaceState(null, "", "/library");
  const harness = createHarness({ libraryOwner: true });
  const list = await harness.client.libraryReleases();
  const policy = await harness.client.libraryPolicy();
  if (list.kind !== "done" || policy.kind !== "done") throw Error("fixture");
  const original = await harness.client.libraryRelease(list.value.items[0].digest);
  if (original.kind !== "done") throw Error("fixture");
  const client = {
    ...harness.client,
    libraryRelease: async () => ({
      ...original,
      value: {
        ...original.value,
        value: {
          ...original.value.value,
          items: [
            ...original.value.value.items,
            { ...original.value.value.items[0], id: "shared", stack: null },
          ],
        },
      },
    }),
    libraryPolicy: async () => ({
      kind: "done" as const,
      value: {
        ...policy.value,
        policy: {
          library_digest: list.value.items[0].digest,
          stages: [],
          cases_stacks: [],
          case_passages: 3,
          case_tokens: 2000,
        },
      },
    }),
  };
  render(
    <LocaleProvider>
      <StudioProvider client={client}>
        <Library />
      </StudioProvider>
    </LocaleProvider>,
  );
  expect(await screen.findByRole("link", { name: "Shared rules" })).toBeTruthy();
  expect(screen.queryByText("Agents do not use this release yet")).toBeNull();
});

it("shows the empty state outside the collapsed release history", async () => {
  window.history.replaceState(null, "", "/library");
  const h = createHarness({ libraryOwner: true });
  const client = {
    ...h.client,
    libraryReleases: async () => ({ kind: "done" as const, value: { items: [], nextCursor: null } }),
  };
  render(
    <LocaleProvider>
      <StudioProvider client={client}>
        <Library />
      </StudioProvider>
    </LocaleProvider>,
  );
  expect(await screen.findByText("No releases yet.", { selector: "p:not(details p)" })).toBeVisible();
});

it("retries a failed policy read and shows the approved fallback", async () => {
  const { fireEvent } = await import("@testing-library/react");
  const h = createHarness({ libraryOwner: true });
  let fail = true;
  const client = {
    ...h.client,
    libraryPolicy: async () =>
      fail ? { kind: "unavailable" as const, code: "read_error" as const } : h.client.libraryPolicy(),
  };
  window.history.replaceState(null, "", "/library");
  render(
    <LocaleProvider>
      <StudioProvider client={client}>
        <Library />
      </StudioProvider>
    </LocaleProvider>,
  );
  expect(await screen.findByRole("alert")).toHaveTextContent("Could not load");
  fail = false;
  fireEvent.click(screen.getByRole("button", { name: "Retry" }));
  expect(await screen.findByRole("link", { name: "TypeScript" })).toBeVisible();
});

it("wraps a long release name in the release detail", async () => {
  const h = createHarness({ libraryOwner: true });
  const list = await h.client.libraryReleases();
  if (list.kind !== "done") throw Error("fixture");
  const release = await h.client.libraryRelease(list.value.items[0].digest);
  if (release.kind !== "done") throw Error("fixture");
  const version = "release".repeat(35);
  const client = {
    ...h.client,
    libraryRelease: async () => ({
      ...release,
      value: { ...release.value, value: { ...release.value.value, version } },
    }),
  };
  window.history.replaceState(null, "", `/library?release=${release.value.value.digest}`);
  render(
    <LocaleProvider>
      <StudioProvider client={client}>
        <Library />
      </StudioProvider>
    </LocaleProvider>,
  );
  expect(await screen.findByRole("heading", { name: version })).toHaveClass("wrap-anywhere");
});

it("shows the default fixture release and explains when agents do not use it", async () => {
  window.history.replaceState(null, "", "/library");
  const { client } = createHarness({ libraryOwner: true });
  render(
    <LocaleProvider>
      <StudioProvider client={client}>
        <Library />
      </StudioProvider>
    </LocaleProvider>,
  );
  expect(await screen.findByRole("link", { name: "TypeScript" })).toBeVisible();
  expect(screen.getByText("Agents do not use this release yet. Turn it on in")).toBeVisible();
  expect(screen.getByRole("link", { name: "Agent Registry" })).toHaveAttribute("href", "/workspace/agents");
});

it("finds the newest approved release on later pages and searches it", async () => {
  const h = createHarness({ libraryOwner: true });
  const page = await h.client.libraryReleases();
  if (page.kind !== "done") throw Error("fixture");
  const approved = page.value.items[0];
  const draft = { ...approved, state: "draft" as const };
  const client = {
    ...h.client,
    libraryReleases: async (cursor?: string) => ({
      kind: "done" as const,
      value: { items: cursor ? [approved] : [draft], nextCursor: cursor ? null : "next" },
    }),
  };
  window.history.replaceState(null, "", "/library");
  render(
    <LocaleProvider>
      <StudioProvider client={client}>
        <Library />
      </StudioProvider>
    </LocaleProvider>,
  );
  expect(await screen.findByRole("link", { name: "TypeScript" })).toBeVisible();
  expect(screen.getByText("Agents do not use this release yet. Turn it on in")).toBeVisible();
  const { fireEvent } = await import("@testing-library/react");
  const input = screen.getByRole("searchbox", { name: "Search library" });
  expect(input).toHaveClass("w-full");
  expect(input.parentElement?.querySelector("span")).toHaveClass("block");
  fireEvent.change(input, { target: { value: "shared-rule" } });
  expect(await screen.findByText(/Results: 1/)).toBeVisible();
});

it.each(["draft", "none"])("opens Releases when there is %s and no approved release", async (scenario) => {
  const h = createHarness({ libraryOwner: true });
  const page = await h.client.libraryReleases();
  if (page.kind !== "done") throw Error("fixture");
  const client = {
    ...h.client,
    libraryReleases: async () => ({
      kind: "done" as const,
      value: {
        items: scenario === "draft" ? [{ ...page.value.items[0], state: "draft" as const }] : [],
        nextCursor: null,
      },
    }),
  };
  window.history.replaceState(null, "", "/library");
  render(
    <LocaleProvider>
      <StudioProvider client={client}>
        <Library />
      </StudioProvider>
    </LocaleProvider>,
  );
  expect(await screen.findByText("No releases yet.", { selector: "p:not(details p)" })).toBeVisible();
  expect(screen.getByText("Releases", { selector: "summary" }).parentElement).toHaveAttribute("open");
});

it("shows a retry instead of a grid when the selected release fails", async () => {
  const h = createHarness({ libraryOwner: true });
  const client = {
    ...h.client,
    libraryRelease: async () => {
      throw Error("failed");
    },
  };
  window.history.replaceState(null, "", "/library");
  render(
    <LocaleProvider>
      <StudioProvider client={client}>
        <Library />
      </StudioProvider>
    </LocaleProvider>,
  );
  expect(await screen.findByRole("alert")).toHaveTextContent("Could not load");
  expect(screen.queryByRole("link", { name: "TypeScript" })).toBeNull();
  expect(screen.getByRole("button", { name: "Retry" })).toBeVisible();
});

it("shows a loading status while the selected release is pending", async () => {
  const h = createHarness({ libraryOwner: true });
  const client = {
    ...h.client,
    libraryRelease: () => new Promise<Awaited<ReturnType<typeof h.client.libraryRelease>>>(() => {}),
  };
  window.history.replaceState(null, "", "/library");
  render(
    <LocaleProvider>
      <StudioProvider client={client}>
        <Library />
      </StudioProvider>
    </LocaleProvider>,
  );
  expect(await screen.findByRole("searchbox", { name: "Search library" })).toBeVisible();
  expect(screen.getAllByRole("status").some((status) => status.textContent?.includes("Loading"))).toBe(true);
});

it("offers retry when the selected release disappears", async () => {
  const h = createHarness({ libraryOwner: true });
  const client = { ...h.client, libraryRelease: async () => ({ kind: "not_found" as const }) };
  window.history.replaceState(null, "", "/library");
  render(
    <LocaleProvider>
      <StudioProvider client={client}>
        <Library />
      </StudioProvider>
    </LocaleProvider>,
  );
  expect(await screen.findByRole("alert")).toHaveTextContent("Could not load");
  expect(screen.getByRole("button", { name: "Retry" })).toBeVisible();
});

it.each([
  ["en", "Used by", "Could not load stack usage."],
  ["vi", "Được dùng bởi", "Không tải được thông tin sử dụng stack."],
])("shows bounded usage and load errors in %s", async (locale, label, error) => {
  localStorage.setItem("aegisflow.locale", locale);
  const h = createHarness({ libraryOwner: true });
  const client = {
    ...h.client,
    libraryUsage: async () => ({
      kind: "done" as const,
      value: {
        items: [
          {
            stackId: "typescript",
            projects: ["One", "Two", "Three", "Four"].map((name) => ({
              name,
              projectId: name,
              paths: ["."],
            })),
          },
        ],
      },
    }),
  };
  window.history.replaceState(null, "", "/library");
  const view = render(
    <LocaleProvider>
      <StudioProvider client={client}>
        <Library />
      </StudioProvider>
    </LocaleProvider>,
  );
  expect(await screen.findByText(`${label}: One, Two, Three +1`)).toBeVisible();
  view.unmount();
  const broken = {
    ...h.client,
    libraryUsage: async () => {
      throw Error("offline");
    },
  };
  render(
    <LocaleProvider>
      <StudioProvider client={broken}>
        <Library />
      </StudioProvider>
    </LocaleProvider>,
  );
  expect(await screen.findByText(error)).toBeVisible();
  expect(await screen.findByRole("heading", { name: "TypeScript" })).toBeVisible();
  localStorage.removeItem("aegisflow.locale");
});
