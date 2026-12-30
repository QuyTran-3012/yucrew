import { fireEvent, render, screen } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import type { AgentDraft } from "@/lib/agent-management";
import { RegistryApproval } from "./registry-approval";
import { activationProblem } from "./activation-messages";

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
  checkedDigest: "abcdefghijklmnop",
  checkResult: { passed: true },
  diff: null,
};
const sources = [
  { projectId: "a", projectName: "Alpha", sourceDigests: ["one"] },
  { projectId: "b", projectName: "Beta", sourceDigests: ["two"] },
];
it("requires each confirmation and a valid reason, and sends exactly the displayed sources", () => {
  const onApprove = vi.fn();
  const { rerender } = render(
    <RegistryApproval
      draft={draft}
      nextVersion={2}
      sources={sources}
      needsEvaluationConfirm
      disabled={false}
      locale="en"
      onApprove={onApprove}
    />,
  );
  const button = screen.getByRole("button", { name: "Approve version 2" });
  expect(button).toBeDisabled();
  fireEvent.change(screen.getByLabelText("Reason"), { target: { value: "   " } });
  expect(button).toBeDisabled();
  fireEvent.change(screen.getByLabelText("Reason"), { target: { value: "x".repeat(501) } });
  expect(button).toBeDisabled();
  fireEvent.change(screen.getByLabelText("Reason"), { target: { value: "approved" } });
  fireEvent.click(screen.getByLabelText(/Text learned in Alpha/));
  fireEvent.click(screen.getByLabelText(/I approve this draft without/));
  expect(button).toBeDisabled();
  fireEvent.click(screen.getByLabelText(/Text learned in Beta/));
  expect(button).toBeEnabled();
  fireEvent.click(button);
  expect(onApprove).toHaveBeenCalledWith({
    digest: draft.checkedDigest,
    reason: "approved",
    confirmUnevaluated: true,
    share: {
      digest: draft.checkedDigest,
      projects: sources.map(({ projectId, sourceDigests }) => ({ projectId, sourceDigests })),
    },
  });
  rerender(
    <RegistryApproval
      draft={{ ...draft, checkedDigest: "new digest" }}
      nextVersion={2}
      sources={sources}
      needsEvaluationConfirm
      disabled={false}
      locale="en"
      onApprove={onApprove}
    />,
  );
  expect(screen.getByRole("button", { name: "Approve version 2" })).toBeDisabled();
  expect(screen.getByLabelText(/Text learned in Alpha/)).not.toBeChecked();
  expect(screen.getByLabelText(/I approve this draft without/)).not.toBeChecked();
});
it("blocks unchecked and failed drafts and externally disabled approval", () => {
  const props = {
    nextVersion: 2,
    sources: [],
    needsEvaluationConfirm: false,
    disabled: true,
    locale: "en" as const,
    onApprove: vi.fn(),
  };
  const { rerender } = render(<RegistryApproval {...props} draft={{ ...draft, checkedDigest: null }} />);
  expect(screen.getByText("Check the draft first.")).toBeVisible();
  rerender(<RegistryApproval {...props} draft={{ ...draft, checkResult: { passed: false } }} />);
  expect(screen.getByText("Check the draft first.")).toBeVisible();
  rerender(<RegistryApproval {...props} draft={draft} />);
  fireEvent.change(screen.getByLabelText("Reason"), { target: { value: "yes" } });
  expect(screen.getByRole("button", { name: "Approve version 2" })).toBeDisabled();
});
it("provides guidance in both languages for every activation problem", () => {
  for (const code of [
    "base_changed",
    "check_failed",
    "evaluation_missing",
    "evaluation_exists",
    "evaluation_failed",
    "release_receipt_missing",
    "share_confirmation_required",
    "share_confirmation_stale",
    "edited_version_active",
    "version_never_active",
    "already_active",
    "snapshot_missing",
    "snapshot_corrupt",
    "snapshot_invalid",
    "snapshot_incompatible",
  ]) {
    expect(activationProblem(code, "en")).not.toContain(code);
    expect(activationProblem(code, "vi")).not.toContain(code);
    expect(activationProblem(code, "en")).not.toBe(activationProblem(code, "vi"));
  }
  expect(activationProblem("unknown_code", "en")).toBe("Review the problem and try again (unknown_code).");
});
it("clears confirmations when sources change and sends null share without sources", () => {
  const onApprove = vi.fn();
  const props = {
    draft,
    nextVersion: 2,
    needsEvaluationConfirm: false,
    disabled: false,
    locale: "en" as const,
    onApprove,
  };
  const { rerender } = render(<RegistryApproval {...props} sources={sources} />);
  fireEvent.change(screen.getByLabelText("Reason"), { target: { value: "yes" } });
  fireEvent.click(screen.getByLabelText(/Text learned in Alpha/));
  fireEvent.click(screen.getByLabelText(/Text learned in Beta/));
  rerender(
    <RegistryApproval {...props} sources={[{ ...sources[0], sourceDigests: ["changed"] }, sources[1]]} />,
  );
  expect(screen.getByLabelText(/Text learned in Alpha/)).not.toBeChecked();
  rerender(<RegistryApproval {...props} sources={[]} />);
  fireEvent.change(screen.getByLabelText("Reason"), { target: { value: "yes" } });
  fireEvent.click(screen.getByRole("button", { name: "Approve version 2" }));
  expect(onApprove).toHaveBeenCalledWith({
    digest: draft.checkedDigest,
    reason: "yes",
    confirmUnevaluated: false,
    share: null,
  });
});
it("keeps the reason and clears confirmations when the checked digest changes", () => {
  const props = {
    draft,
    sources,
    nextVersion: 2,
    needsEvaluationConfirm: true,
    disabled: false,
    locale: "en" as const,
    onApprove: vi.fn(),
  };
  const { rerender } = render(<RegistryApproval {...props} />);
  fireEvent.change(screen.getByLabelText("Reason"), { target: { value: "Reviewed" } });
  fireEvent.click(screen.getByLabelText(/Text learned in Alpha/));
  const boxes = screen.getAllByRole("checkbox");
  fireEvent.click(boxes[boxes.length - 1]);
  rerender(<RegistryApproval {...props} draft={{ ...draft, checkedDigest: "new-digest" }} />);
  expect(screen.getByLabelText("Reason")).toHaveValue("Reviewed");
  expect(screen.getAllByRole("checkbox").every((box) => !(box as HTMLInputElement).checked)).toBe(true);
});
