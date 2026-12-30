import { fireEvent, render, screen } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { createHarness } from "@/lib/fixture/test-harness";
import type { AgentRegistry, DraftChanges } from "@/lib/agent-management";
import { stageLabel } from "@/lib/registry";
import { changesOf, invalidFields, valuesOf, type FormValues } from "./form-values";
import { RegistryForm } from "./registry-form";

type Stage = AgentRegistry["stages"][number];
async function sample() {
  const stages = (await createHarness().client.agentRegistry()).value.stages;
  const original = stages.find((s) => s.kind === "llm" && s.settings)!;
  const stage: Stage = {
    ...original,
    settings: {
      ...original.settings!,
      prompt: "Hello",
      cliOrder: ["claude", "codex"],
      modelTier: "strong",
      tokenLimit: 5000,
      minutes: 10,
      skills: [
        { id: "one", summary: "First skill", enabled: true, available: true, reason: null },
        { id: "two", summary: "Second skill", enabled: false, available: false, reason: "root_missing" },
      ],
    },
  };
  return {
    stage,
    stages: [stage, { ...stage, id: "review", kind: "llm" }, { ...stage, id: "gate_plan", kind: "gate" }],
  };
}

it("overlays drafts and emits only changed settings with role keys", async () => {
  const { stage } = await sample();
  const base = valuesOf(stage);
  expect(changesOf(stage, base)).toEqual({});
  const cases: [Partial<FormValues>, DraftChanges][] = [
    [{ prompt: "New" }, { prompts: { [stage.id]: "New" } }],
    [{ skills: ["two"] }, { skills: { [stage.id]: ["two"] } }],
    [{ cliOrder: ["codex"] }, { cli_order: { [stage.role]: ["codex"] } }],
    [{ modelTier: "cheap" }, { model_tier: { [stage.role]: "cheap" } }],
    [{ tokenLimit: "6000" }, { token_limit: { [stage.id]: 6000 } }],
    [{ minutes: "20" }, { minutes: { [stage.id]: 20 } }],
  ];
  for (const [edit, expected] of cases) {
    expect(changesOf(stage, { ...base, ...edit })).toEqual(expected);
    expect(changesOf(stage, valuesOf(stage, expected))).toEqual(expected);
    expect(changesOf(stage, { ...valuesOf(stage, expected), ...base })).toEqual({});
  }
  expect(changesOf(stage, { ...base, skills: ["one", "one"] })).toEqual({});
  expect(invalidFields({ ...base, tokenLimit: "", minutes: "1.5" })).toEqual(["tokenLimit", "minutes"]);
  expect(changesOf(stage, { ...base, tokenLimit: "", minutes: "1.5" })).toEqual({});
});

it("labels controls, reports changes and explains shared and unavailable settings", async () => {
  const { stage, stages } = await sample();
  const values = valuesOf(stage);
  const onChange = vi.fn();
  render(
    <RegistryForm
      stage={stage}
      stages={stages}
      values={values}
      onChange={onChange}
      disabled={false}
      locale="en"
    />,
  );
  expect(screen.getByRole("heading", { level: 3, name: "What you can change" })).toBeVisible();
  const edits = [
    ["Prompt", "New", { prompt: "New" }],
    ["CLI order", "codex", { cliOrder: ["codex"] }],
    ["Model level", "cheap", { modelTier: "cheap" }],
    ["Token limit per attempt", "7000", { tokenLimit: "7000" }],
    ["Time limit (minutes)", "12", { minutes: "12" }],
  ] as const;
  for (const [label, value, edit] of edits) {
    fireEvent.change(screen.getByLabelText(label), { target: { value } });
    expect(onChange).toHaveBeenLastCalledWith({ ...values, ...edit });
  }
  fireEvent.click(screen.getByLabelText(/First skill/));
  expect(onChange).toHaveBeenLastCalledWith({ ...values, skills: [] });
  expect(screen.getByLabelText(/Second skill/)).toBeDisabled();
  expect(screen.getByText(/Not installed/)).toBeVisible();
  expect(screen.getAllByText(new RegExp(`Also changes: ${stageLabel("review", "en")}`))).toHaveLength(2);
  expect(screen.getByText("5 of 6,000 characters")).toBeVisible();
});

it("preserves unfamiliar CLI order, marks invalid numbers and translates", async () => {
  const { stage, stages } = await sample();
  const values = { ...valuesOf(stage), cliOrder: ["other"], tokenLimit: "", minutes: "1.5" };
  const { rerender } = render(
    <RegistryForm
      stage={stage}
      stages={stages}
      values={values}
      onChange={() => {}}
      disabled={false}
      locale="en"
    />,
  );
  expect(screen.getByLabelText("CLI order")).toHaveValue("other");
  for (const label of ["Token limit per attempt", "Time limit (minutes)"]) {
    const field = screen.getByLabelText(label);
    expect(field).toHaveAttribute("aria-invalid", "true");
    expect(document.getElementById(field.getAttribute("aria-describedby")!)).toHaveTextContent(
      "whole number",
    );
  }
  rerender(
    <RegistryForm
      stage={{ ...stage, settings: { ...stage.settings!, skills: [] } }}
      stages={[stage]}
      values={values}
      onChange={() => {}}
      disabled
      locale="vi"
    />,
  );
  expect(screen.getByText("Stage này không có.")).toBeVisible();
  expect(screen.getByLabelText("Prompt")).toBeDisabled();
  expect(screen.queryByText(/Also changes:/)).not.toBeInTheDocument();
});

const askMock = vi.hoisted(() => ({ openAsk: vi.fn(), enabled: false }));
vi.mock("@/features/ask-manager/ask-provider", () => ({
  useOptionalAsk: () => (askMock.enabled ? { openAsk: askMock.openAsk } : null),
}));

it("offers drafting only when editable and preserves typed values", async () => {
  askMock.enabled = true;
  const { stage, stages } = await sample();
  const values = { ...valuesOf(stage), prompt: "Typed text" };
  const onChange = vi.fn();
  const view = render(
    <RegistryForm
      stage={stage}
      stages={stages}
      values={values}
      onChange={onChange}
      disabled={false}
      locale="en"
    />,
  );
  fireEvent.click(screen.getByRole("button", { name: "Draft with AI" }));
  expect(askMock.openAsk).toHaveBeenLastCalledWith({
    projectId: null,
    draftStage: { id: stage.id, name: stageLabel(stage.id, "en") },
  });
  expect(screen.getByLabelText("Prompt")).toHaveValue("Typed text");
  expect(onChange).not.toHaveBeenCalled();
  view.rerender(
    <RegistryForm stage={stage} stages={stages} values={values} onChange={onChange} disabled locale="en" />,
  );
  expect(screen.queryByRole("button", { name: "Draft with AI" })).toBeNull();
  askMock.enabled = false;
});
