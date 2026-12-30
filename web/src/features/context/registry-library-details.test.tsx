import { fireEvent, render, screen } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { StudioProvider } from "@/lib/studio-provider";
import { createHarness } from "@/lib/fixture/test-harness";
import { RegistryLibrary } from "./registry-library";
import { RegistryDraft } from "./registry-draft";
import { RegistryHistory } from "./registry-history";
import { LibraryDiff } from "./library-diff";
import { libraryCheck, libraryMessages } from "./library-messages";
import { activationMessages, activationProblem } from "./activation-messages";
import { bounds, type Limit } from "./library-values";
import { defaultLibraryStages } from "@/lib/fixture/library-data";
import { RegistryEditor } from "./registry-editor";

it.each(["en", "vi"] as const)("explains every Library error at the card and draft in %s", async (locale) => {
  const h = createHarness();
  const made = await h.client.createDraft({
    stageId: "plan",
    changes: { library: { global: { library_digest: "0".repeat(64), stages: [], cases_stacks: [] } } },
    key: "errors",
  });
  if (made.kind !== "recorded") throw Error("draft");
  const draft = await h.client.agentDraft(made.value.id);
  const cases = [
    ...Object.keys(libraryMessages[locale].errors).map((errorCode) => ({
      code: "library_available",
      passed: false,
      errorCode,
    })),
    { code: "library_budget", passed: false },
  ];
  for (const check of cases) {
    const checks = [check];
    const view = render(
      <StudioProvider client={h.client}>
        <RegistryLibrary
          policy={{ policy: null, version: null, pilotPassed: false, defaultStages: defaultLibraryStages }}
          stages={defaultLibraryStages}
          values={null}
          onChange={vi.fn()}
          disabled={false}
          stageEdited={false}
          checks={checks}
          locale={locale}
        />
        <RegistryDraft draft={{ ...draft, checkResult: { checks, passed: false } }} locale={locale} />
      </StudioProvider>,
    );
    expect(screen.getAllByText(libraryCheck(check, locale)!)).toHaveLength(2);
    view.unmount();
  }
});
it.each(["en", "vi"] as const)(
  "shows first Library after none and only changed limits, with old values in %s",
  (locale) => {
    const stage = {
      stage_id: "plan",
      kinds: ["rule"],
      foundation_tokens: 1200,
      stack_tokens: 3000,
      total_tokens: 10000,
    };
    const first = render(
      <LibraryDiff old={null} next={{ version: "r1", stages: [stage] }} locale={locale} />,
    );
    expect(screen.getByText(`${libraryMessages[locale].noLibrary} → r1`)).toBeVisible();
    expect(screen.queryByText(new RegExp(`${libraryMessages[locale].before} `))).toBeNull();
    first.unmount();
    render(
      <LibraryDiff
        old={{ version: "r1", stages: [stage] }}
        next={{ version: "r2", stages: [{ ...stage, stack_tokens: 2000 }] }}
        locale={locale}
      />,
    );
    expect(screen.getAllByText(/Plan|Lập kế hoạch/)).toHaveLength(1);
    expect(
      screen.getByText(
        new RegExp(`${libraryMessages[locale].before}.*3[,.]000.*${libraryMessages[locale].after}.*2[,.]000`),
      ),
    ).toBeVisible();
    expect(screen.queryByText(new RegExp(`${libraryMessages[locale].limits.foundation_tokens}:`))).toBeNull();
  },
);
it.each(["en", "vi"] as const)("shows history with no Library and withdrawn rights in %s", (locale) => {
  const m = activationMessages[locale];
  const item = {
    revision: 1,
    version: "old",
    action: "activate",
    actorName: "Owner",
    time: "2026-12-27T00:00:00Z",
    reason: "Reviewed",
    unevaluated: null,
    shared: false,
    rollbackAvailable: true,
    libraryVersion: null,
    libraryRevoked: false,
  };
  render(
    <RegistryHistory
      items={[
        item,
        {
          ...item,
          revision: 2,
          version: "new",
          libraryVersion: "r1",
          libraryRevoked: true,
          rollbackAvailable: false,
        },
      ]}
      locale={locale}
      currentVersion={null}
      disabled={false}
      hasMore={false}
      onMore={vi.fn()}
      onRollback={vi.fn()}
      onUseInstalled={vi.fn()}
    />,
  );
  expect(screen.getByText(m.noLibrary)).toBeVisible();
  expect(screen.getByText("r1")).toBeVisible();
  expect(screen.getByText(m.libraryRevoked)).toBeVisible();
  expect(activationProblem("library_missing", locale)).not.toBe(activationProblem("library_revoked", locale));
  expect(activationProblem("library_missing", locale)).not.toMatch(/\(library_missing\)/);
  expect(activationProblem("library_revoked", locale)).not.toMatch(/\(library_revoked\)/);
});
it.each(Object.entries(bounds) as [Limit, number][])(
  "validates %s boundaries beside the field and blocks save",
  async (key, max) => {
    const h = createHarness();
    const stages = (await h.client.agentRegistry()).value.stages;
    render(
      <StudioProvider client={h.client}>
        <RegistryEditor
          stage={stages.find((s) => s.id === "plan")!}
          stages={stages}
          locale="en"
          onSelectStage={() => {}}
        />
      </StudioProvider>,
    );
    const select = await screen.findByRole("combobox", { name: "Release" });
    await screen.findByRole("option", { name: /r51/ });
    fireEvent.change(select, {
      target: { value: (await import("@/lib/fixture/library-data")).fixtureLibraryReleases[0].digest },
    });
    const field = await screen.findByRole("spinbutton", { name: `Plan · ${libraryMessages.en.limits[key]}` });
    for (const value of [String(max + 1), "-1", "1.5", ""]) {
      fireEvent.change(field, { target: { value } });
      expect(field).toHaveAttribute("aria-invalid", "true");
      expect(screen.getByRole("button", { name: "Save draft" })).toBeDisabled();
      expect(screen.getByText(libraryMessages.en.invalidLimit(max))).toBeVisible();
    }
    for (const value of ["0", String(max)]) {
      fireEvent.change(field, { target: { value } });
      expect(field).toHaveAttribute("aria-invalid", "false");
    }
  },
);
it("keeps both languages on the same message keys", () => {
  for (const table of [libraryMessages, activationMessages])
    expect(Object.keys(table.en).sort()).toEqual(Object.keys(table.vi).sort());
  expect(Object.keys(libraryMessages.en.errors)).toEqual(Object.keys(libraryMessages.vi.errors));
  expect(Object.keys(libraryMessages.en.kinds)).toEqual(Object.keys(libraryMessages.vi.kinds));
  expect(Object.keys(libraryMessages.en.limits)).toEqual(Object.keys(libraryMessages.vi.limits));
});

it("shows stack names instead of internal identifiers in the library diff", () => {
  render(
    <LibraryDiff
      old={{ version: "r1", stages: [], cases_stacks: [] }}
      next={{ version: "r2", stages: [], cases_stacks: ["nextjs", "postgresql"] }}
      locale="en"
    />,
  );
  expect(screen.getByText(/Next\.js, PostgreSQL/)).toBeVisible();
  expect(screen.queryByText(/nextjs|postgresql/)).toBeNull();
});
