import { fireEvent, render, screen, waitFor, cleanup } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import type { components } from "@/generated/api";
import { createHarness } from "@/lib/fixture/test-harness";
import { LocaleProvider } from "@/lib/i18n/provider";
import { StudioProvider } from "@/lib/studio-provider";
import * as content from "./content";
import { Library } from "./library";
import { LibraryStack } from "./stack";

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});
it("parses each visible entry once when searching and switching tabs", async () => {
  const harness = createHarness({ libraryOwner: true });
  const list = await harness.client.libraryReleases();
  const policy = await harness.client.libraryPolicy();
  if (list.kind !== "done" || policy.kind !== "done") throw Error("fixture");
  const original = await harness.client.libraryRelease(list.value.items[0].digest);
  if (original.kind !== "done") throw Error("fixture");
  const client = {
    ...harness.client,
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
  const spy = vi.spyOn(content, "parseItem");
  window.history.replaceState(null, "", "/library");
  const view = render(
    <LocaleProvider>
      <StudioProvider client={client}>
        <Library />
      </StudioProvider>
    </LocaleProvider>,
  );
  await screen.findByRole("link", { name: "TypeScript" });
  const first = spy.mock.calls.length;
  expect(first).toBe(original.value.value.items.filter((item) => item.state !== "revoked_rights").length);
  fireEvent.change(screen.getByRole("searchbox", { name: "Search library" }), { target: { value: "json" } });
  fireEvent.change(screen.getByRole("searchbox", { name: "Search library" }), {
    target: { value: "review" },
  });
  expect(spy).toHaveBeenCalledTimes(first);
  view.unmount();
  spy.mockClear();
  window.history.replaceState(null, "", "/library/typescript");
  render(
    <LocaleProvider>
      <StudioProvider client={client}>
        <LibraryStack stack="typescript" />
      </StudioProvider>
    </LocaleProvider>,
  );
  await screen.findByRole("tab", { name: "Rules" });
  await waitFor(() => expect(spy.mock.calls.length).toBeGreaterThan(0));
  const second = spy.mock.calls.length;
  expect(second).toBe(first);
  fireEvent.click(screen.getByRole("tab", { name: "Rules" }));
  fireEvent.click(screen.getByRole("tab", { name: "Sample files" }));
  expect(spy).toHaveBeenCalledTimes(second);
});

it("reuses matching digests after refresh and drops withdrawn content", async () => {
  const { renderHook } = await import("@testing-library/react");
  const { useParsedEntries } = await import("./parsed-entries");
  const harness = createHarness({ libraryOwner: true });
  const list = await harness.client.libraryReleases();
  if (list.kind !== "done") throw Error("fixture");
  const release = await harness.client.libraryRelease(list.value.items[0].digest);
  if (release.kind !== "done") throw Error("fixture");
  const item: components["schemas"]["ItemView"] = { ...release.value.value.items[0], state: "usable" };
  const spy = vi.spyOn(content, "parseItem");
  const hook = renderHook(({ items }) => useParsedEntries(items), { initialProps: { items: [item] } });
  expect(spy).toHaveBeenCalledTimes(1);
  hook.rerender({ items: [{ ...item }] });
  expect(spy).toHaveBeenCalledTimes(1);
  hook.rerender({ items: [{ ...item, state: "revoked_rights" as const }] });
  expect(hook.result.current.size).toBe(0);
  hook.rerender({ items: [item] });
  expect(spy).toHaveBeenCalledTimes(2);
});
