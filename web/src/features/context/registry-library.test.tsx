import type { DraftChanges } from "@/lib/agent-management";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { expect, it } from "vitest";
import { StudioProvider } from "@/lib/studio-provider";
import { createHarness } from "@/lib/fixture/test-harness";
import { RegistryEditor } from "./registry-editor";

async function editor(owner = true, choose = false) {
  const h = createHarness({ libraryOwner: owner });
  const stages = (await h.client.agentRegistry()).value.stages;
  const stage = stages.find((s) => s.id === "plan")!;
  render(
    <StudioProvider client={h.client}>
      <RegistryEditor stage={stage} stages={stages} locale="en" onSelectStage={() => {}} />
    </StudioProvider>,
  );
  await screen.findByLabelText("Prompt");
  if (choose) {
    const select = await screen.findByRole("combobox", { name: "Release" });
    await within(select).findByRole("option", { name: /r51/ });
    fireEvent.change(select, {
      target: { value: (await import("@/lib/fixture/library-data")).fixtureLibraryReleases[0].digest },
    });
  }
  return h;
}
it("chooses only approved releases and loads more on demand with the app Select", async () => {
  await editor();
  const select = await screen.findByRole("combobox", { name: "Release" });
  expect(select).toHaveAttribute("data-slot", "select");
  expect(await within(select).findByRole("option", { name: /r49/ })).toBeDisabled();
  expect(within(select).getByRole("option", { name: /r47/ })).toBeDisabled();
  expect(within(select).getByRole("option", { name: /r46/ })).toBeDisabled();
  expect(within(select).queryByRole("option", { name: /^r1$/ })).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Load more releases" }));
  expect(await within(select).findByRole("option", { name: /r1 / })).toBeDisabled();
});
it("sends only the changed stage, restores defaults and locks cases and the stage form", async () => {
  const h = await editor(true, true);
  const field = await screen.findByRole("spinbutton", { name: "Plan · Foundation tokens" });
  fireEvent.change(field, { target: { value: "0" } });
  expect(screen.getByLabelText("Prompt")).toBeDisabled();
  expect(screen.getByRole("switch", { name: "Serve cases" })).toBeDisabled();
  fireEvent.click(screen.getByRole("button", { name: "Save draft" }));
  await screen.findByText("Draft saved. Check it next.");
  const draft = (await h.client.agentDrafts()).items[0];
  expect(Object.keys(draft.changes)).toEqual(["library"]);
  expect((draft.changes as DraftChanges).library?.global.stages).toEqual([
    { stage_id: "plan", foundation_tokens: 0, stack_tokens: 3000, total_tokens: 10000 },
  ]);
  fireEvent.click(screen.getByRole("button", { name: "Use the defaults" }));
  expect(field).toHaveValue(1200);
});
it("disables the library when the stage form has changes", async () => {
  await editor();
  fireEvent.change(screen.getByLabelText("Prompt"), { target: { value: "A changed prompt" } });
  expect(await screen.findByRole("combobox", { name: "Release" })).toBeDisabled();
});
it("keeps library selection and limits after a stale save", async () => {
  const h = await editor(true, true);
  const field = await screen.findByRole("spinbutton", { name: "Plan · Foundation tokens" });
  fireEvent.change(field, { target: { value: "100" } });
  fireEvent.click(screen.getByRole("button", { name: "Save draft" }));
  await screen.findByText("Draft saved. Check it next.");
  const draft = (await h.client.agentDrafts()).items[0];
  await h.client.editDraft({
    ...draft,
    key: crypto.randomUUID(),
    changes: { library: { global: { ...(draft.changes as DraftChanges).library!.global, stages: [] } } },
  });
  const select = screen.getByRole("combobox", { name: "Release" });
  const releases = await h.client.libraryReleases();
  if (releases.kind !== "done") throw Error("releases");
  fireEvent.change(select, { target: { value: releases.value.items[1].digest } });
  fireEvent.change(field, { target: { value: "200" } });
  fireEvent.click(screen.getByRole("button", { name: "Save draft" }));
  await screen.findByRole("button", { name: "Use mine" });
  expect(select).toHaveValue(releases.value.items[1].digest);
  expect(field).toHaveValue(200);
  fireEvent.click(screen.getByRole("button", { name: "Use mine" }));
  await waitFor(async () =>
    expect(
      ((await h.client.agentDrafts()).items[0].changes as DraftChanges).library?.global.library_digest,
    ).toBe(releases.value.items[1].digest),
  );
});
it("hides the entire library from a non owner", async () => {
  await editor(false);
  await waitFor(() => expect(screen.getByRole("button", { name: "Save draft" })).toBeDisabled());
  expect(screen.queryByRole("heading", { name: "Library" })).toBeNull();
});
