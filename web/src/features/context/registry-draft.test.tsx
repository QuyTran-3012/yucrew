import { fireEvent, render, screen } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import type { AgentDraft } from "@/lib/agent-management";
import { stageLabel } from "@/lib/registry";
import { RegistryDraft } from "./registry-draft";
const draft: AgentDraft = {
  id: "d",
  stageId: null,
  base: "base",
  baseEffective: true,
  changes: {},
  sources: [],
  state: "open",
  revision: 1,
  etag: '"1"',
  checkedDigest: null,
  checkResult: null,
  diff: {
    prompts: { a: { old: "a", new: "b", unified: "-a\n+b" } },
    token_limit: { a: { old: 1000, new: 9000 } },
  },
};
it("shows an empty draft and an unchecked draft", () => {
  const { rerender } = render(<RegistryDraft draft={null} locale="en" />);
  expect(screen.getByText(/No changes\. Edit anything/)).toBeVisible();
  rerender(<RegistryDraft draft={draft} locale="en" />);
  expect(screen.getByText("Not checked yet.")).toBeVisible();
  expect(screen.getByText("-a +b")).toHaveAttribute("tabindex", "0");
});
it.each([
  ["en", "Failed", "Not in use"],
  ["vi", "Không đạt", "Chưa dùng"],
] as const)("shows checks and numbers in %s", (locale, failed, badge) => {
  render(
    <RegistryDraft
      locale={locale}
      draft={{
        ...draft,
        checkResult: {
          passed: false,
          checks: [
            { code: "token_limit", passed: false, value: 500000, limit: 400000 },
            { code: "minutes", passed: true },
            { code: "future_check", passed: false },
          ],
        },
      }}
    />,
  );
  expect(screen.getByText(badge)).toBeVisible();
  expect(screen.getAllByText(failed)).toHaveLength(2);
  expect(screen.getByText(/500,000|500\.000/)).toBeVisible();
  expect(screen.getByText("future_check")).toBeVisible();
});
it("explains an unavailable diff", () => {
  render(<RegistryDraft locale="en" draft={{ ...draft, diff: null }} />);
  expect(
    screen.getByText("The version this draft is based on cannot be read, so the differences are not shown."),
  ).toBeVisible();
});

const askMock = vi.hoisted(() => ({ openAsk: vi.fn(), enabled: false }));
vi.mock("@/features/ask-manager/ask-provider", () => ({
  useOptionalAsk: () => (askMock.enabled ? { openAsk: askMock.openAsk } : null),
}));

it("offers an explanation only for a draft", () => {
  askMock.enabled = true;
  const view = render(<RegistryDraft draft={null} locale="en" stageId="plan" />);
  expect(screen.queryByRole("button", { name: "Explain changes" })).toBeNull();
  view.rerender(<RegistryDraft draft={draft} locale="en" stageId="plan" />);
  fireEvent.click(screen.getByRole("button", { name: "Explain changes" }));
  expect(askMock.openAsk).toHaveBeenLastCalledWith({
    projectId: null,
    ask: {
      kind: "explain",
      screen: "registry:plan",
      text: `Explain the draft of ${stageLabel("plan", "en")}`,
    },
  });
  askMock.enabled = false;
});

it.each([
  ["en", "Release", "No library", "Policy limits by stage"],
  ["vi", "Bản phát hành", "Chưa có thư viện", "Giới hạn chính sách theo giai đoạn"],
] as const)(
  "shows library metadata without inventing a previous version in %s",
  (locale, release, missing, policy) => {
    render(
      <RegistryDraft
        locale={locale}
        draft={{
          ...draft,
          diff: {
            library: {
              global: {
                old: null,
                new: { version: "r2", stages: [{ stage_id: "plan", total_tokens: 10000 }], cases_stacks: [] },
              },
            },
          },
        }}
      />,
    );
    expect(screen.getByText(release)).toBeVisible();
    expect(screen.getByText(new RegExp(`${missing}.*r2`))).toBeVisible();
    expect(screen.getByText(policy)).toBeVisible();
    expect(screen.queryByText(/\[object Object\]/)).toBeNull();
  },
);

it("says that edits are not saved yet instead of no changes", () => {
  const view = render(<RegistryDraft draft={null} locale="en" unsaved />);
  expect(screen.getByText("Your edits are not saved yet.")).toBeVisible();
  view.rerender(<RegistryDraft draft={null} locale="en" />);
  expect(screen.queryByText("Your edits are not saved yet.")).toBeNull();
  expect(screen.getByText(/^No changes/)).toBeVisible();
});
