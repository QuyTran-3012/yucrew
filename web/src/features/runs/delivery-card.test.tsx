import { render, screen } from "@testing-library/react";
import { expect, it } from "vitest";
import { LocaleProvider } from "@/lib/i18n/provider";
import { StudioProvider } from "@/lib/studio-provider";
import { createHarness } from "@/lib/fixture/test-harness";
import type { DeliveryView } from "@/lib/studio-client";
import { DeliveryCard, reasonText } from "./delivery-card";

const view = (delivery: DeliveryView, locale: "en" | "vi" = "en") => {
  localStorage.setItem("aegisflow.locale", locale);
  const h = createHarness();
  h.client.getDelivery = async () => delivery;
  return {
    h,
    ui: (
      <LocaleProvider>
        <StudioProvider client={h.client}>
          <DeliveryCard requestId="request" revision={1} />
        </StudioProvider>
      </LocaleProvider>
    ),
  };
};
const operation = (state: DeliveryView["push"]["state"], previousHeadSha: string | null = null) => ({
  state,
  previousHeadSha,
  settledAt: state === "confirmed" ? "2026-12-24T03:00:00Z" : null,
});
const base: DeliveryView = {
  mode: "none",
  repository: null,
  branch: null,
  baseSha: null,
  headSha: null,
  number: null,
  url: null,
  mergeReasons: [],
  checkedAt: null,
  mergeSupported: null,
  reason: null,
  push: operation("none"),
  pull: operation("none"),
  merge: { state: "none", sha: null, source: null, verification: null, checkedAt: null },
  close: { state: "none", code: null, settledAt: null },
  carriedApprovals: [],
};

it.each(["en", "vi"] as const)("renders none, simulated and real delivery in %s", async (locale) => {
  const cases: [DeliveryView, RegExp][] = [
    [base, locale === "vi" ? /chưa có gì được đẩy/i : /nothing has been pushed/i],
    [
      {
        ...base,
        mode: "simulated",
        repository: "owner/notes",
        push: operation("confirmed"),
        pull: operation("confirmed"),
      },
      locale === "vi" ? /mô phỏng/i : /simulated/i,
    ],
    [
      {
        ...base,
        mode: "real",
        repository: "owner\/notes",
        branch: "aegisflow\/req",
        baseSha: "a".repeat(40),
        headSha: "b".repeat(40),
        number: 7,
        url: "https://github.example/pull/7",
        mergeSupported: false,
        push: operation("confirmed"),
        pull: operation("confirmed"),
      },
      locale === "vi" ? /pull request nháp #7/i : /draft pull request #7/i,
    ],
  ];
  for (const [delivery, expected] of cases) {
    const { h, ui } = view(delivery, locale);
    h.client.getDelivery = async () => delivery;
    const { unmount } = render(ui);
    expect(await screen.findByText(expected)).toBeVisible();
    unmount();
  }
  localStorage.clear();
});

it("explains push-only, unknown and pull-confirmed states", async () => {
  const { ui } = view({
    ...base,
    mode: "real",
    reason: "auth",
    push: operation("confirmed"),
    pull: operation("failed"),
  });
  render(ui);
  expect(await screen.findByText(/branch was pushed; the pull request wasn't created/i)).toBeVisible();
  expect(screen.getByText(/check the token's access/i)).toBeVisible();
  localStorage.clear();
});

it.each([
  ["auth", "token's access"],
  ["stale_revision", "base branch moved"],
  ["reconciliation_required", "someone else"],
  ["timeout", "try again"],
  ["security_blocked", "security findings"],
  ["environment_missing", "sandbox image"],
  ["artifact_invalid", "final checks again"],
  ["future", "future"],
] as const)("has an actionable sentence for %s", (code, phrase) =>
  expect(reasonText(code, "en").toLowerCase()).toContain(phrase.toLowerCase()),
);

it.each([
  [{ push: operation("unknown"), pull: operation("none") }, /answer was lost.*don't push by hand/i],
  [{ push: operation("confirmed"), pull: operation("intended") }, /pull request is being created/i],
  [{ push: operation("confirmed"), pull: operation("confirmed") }, /no merge is waiting/i],
  [
    { push: { ...operation("none"), previousHeadSha: "c".repeat(40) }, pull: operation("none") },
    /an earlier commit was delivered/i,
  ],
] as const)("explains the state %#", async (states, expected) => {
  const { ui } = view({ ...base, mode: "real", ...states });
  render(ui);
  expect(await screen.findByText(expected)).toBeVisible();
  expect(screen.queryByRole("button", { name: /approve/i })).not.toBeInTheDocument();
});

it.each([
  [
    { merge: { ...base.merge, state: "merged", source: "aegisflow", verification: "verified" } },
    /merged by yucrew/i,
    false,
  ],
  [
    { merge: { ...base.merge, state: "merged", source: "external", verification: "external_unverified" } },
    /merged outside yucrew/i,
    true,
  ],
  [{ close: { state: "intended", code: null, settledAt: null } }, /is closing the pull request/i, false],
  [{ close: { state: "failed", code: "forbidden", settledAt: null } }, /because it is not allowed/i, false],
] as const)("says how a merge or a close ended %#", async (change, sentence, warns) => {
  render(view({ ...base, mode: "real", ...change } as DeliveryView).ui);
  expect(await screen.findByText(sentence)).toBeVisible();
  expect(screen.queryByText(/was not the content that was checked/) !== null).toBe(warns);
});
