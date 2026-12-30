import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { expect, it } from "vitest";
import { LocaleProvider } from "@/lib/i18n/provider";
import { StudioProvider } from "@/lib/studio-provider";
import { createHarness } from "@/lib/fixture/test-harness";
import { RegistryEditor } from "./registry-editor";
import { activationProblem } from "./activation-messages";

it("saves and checks a draft", async () => {
  const h = createHarness();
  const stages = (await h.client.agentRegistry()).value.stages;
  const stage = stages.find((s) => s.kind === "llm")!;
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <RegistryEditor stage={stage} stages={stages} locale="en" onSelectStage={() => {}} />
      </StudioProvider>
    </LocaleProvider>,
  );
  const prompt = await screen.findByLabelText("Prompt");
  fireEvent.change(prompt, { target: { value: "A changed prompt" } });
  fireEvent.click(screen.getByRole("button", { name: "Save draft" }));
  fireEvent.click(await screen.findByRole("button", { name: "Check" }));
  expect(await screen.findAllByText("Passed")).not.toHaveLength(0);
});

it("retries a lost answer with the same key", async () => {
  const h = createHarness();
  const stages = (await h.client.agentRegistry()).value.stages;
  const stage = stages.find((s) => s.kind === "llm")!;
  const original = h.client.createDraft;
  const keys: string[] = [];
  h.client.createDraft = async (input) => {
    keys.push(input.key);
    const result = await original(input);
    return keys.length === 1 ? { kind: "result_unknown" } : result;
  };
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <RegistryEditor stage={stage} stages={stages} locale="en" onSelectStage={() => {}} />
      </StudioProvider>
    </LocaleProvider>,
  );
  fireEvent.change(await screen.findByLabelText("Prompt"), { target: { value: "Changed prompt" } });
  fireEvent.click(screen.getByRole("button", { name: "Save draft" }));
  fireEvent.click(await screen.findByRole("button", { name: "Send again" }));
  expect(await screen.findByRole("status")).toHaveTextContent("Draft saved. Check it next.");
  expect(keys).toHaveLength(2);
  expect(keys[0]).toEqual(keys[1]);
});

it("confirms before discarding a saved draft", async () => {
  const h = createHarness();
  const stages = (await h.client.agentRegistry()).value.stages;
  const stage = stages.find((s) => s.kind === "llm")!;
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <RegistryEditor stage={stage} stages={stages} locale="en" onSelectStage={() => {}} />
      </StudioProvider>
    </LocaleProvider>,
  );
  fireEvent.change(await screen.findByLabelText("Prompt"), { target: { value: "Changed prompt" } });
  fireEvent.click(screen.getByRole("button", { name: "Save draft" }));
  fireEvent.click(await screen.findByRole("button", { name: "Discard draft" }));
  const dialog = screen.getByRole("dialog");
  expect((await h.client.agentDrafts()).items.filter((d) => d.state === "open")).toHaveLength(1);
  fireEvent.click(within(dialog).getByRole("button", { name: "Discard draft" }));
  await waitFor(() => expect(screen.queryByRole("button", { name: "Check" })).not.toBeInTheDocument());
  expect(screen.getByText("Draft discarded.")).toBeVisible();
});

it.each(["Use mine", "Use theirs"])("resolves a stale draft with %s", async (choice) => {
  const h = createHarness();
  const stages = (await h.client.agentRegistry()).value.stages;
  const stage = stages.find((s) => s.kind === "llm")!;
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <RegistryEditor stage={stage} stages={stages} locale="en" onSelectStage={() => {}} />
      </StudioProvider>
    </LocaleProvider>,
  );
  const prompt = await screen.findByLabelText("Prompt");
  fireEvent.change(prompt, { target: { value: "First draft" } });
  fireEvent.click(screen.getByRole("button", { name: "Save draft" }));
  await screen.findByRole("button", { name: "Check" });
  fireEvent.change(prompt, { target: { value: "My text" } });
  const draft = (await h.client.agentDrafts()).items[0];
  await h.client.editDraft({
    id: draft.id,
    revision: draft.revision,
    etag: draft.etag,
    key: crypto.randomUUID(),
    changes: { prompts: { [stage.id]: "Their text" } },
  });
  fireEvent.click(screen.getByRole("button", { name: "Save draft" }));
  fireEvent.click(await screen.findByRole("button", { name: choice }));
  if (choice === "Use mine") await screen.findByRole("status");
  expect(prompt).toHaveValue(choice === "Use mine" ? "My text" : "Their text");
});

it("preserves unsaved text across locale and equivalent stage changes", async () => {
  const h = createHarness();
  const stages = (await h.client.agentRegistry()).value.stages;
  const stage = stages.find((s) => s.kind === "llm")!;
  const view = (locale: "en" | "vi") => (
    <StudioProvider client={h.client}>
      <RegistryEditor stage={{ ...stage }} stages={[...stages]} locale={locale} onSelectStage={() => {}} />
    </StudioProvider>
  );
  const { rerender } = render(view("en"));
  fireEvent.change(await screen.findByLabelText("Prompt"), { target: { value: "Unsaved text" } });
  await act(async () => {
    rerender(view("vi"));
    await Promise.resolve();
  });
  expect(screen.getByLabelText("Prompt")).toHaveValue("Unsaved text");
});

it("describes discard and uses the outline button", async () => {
  const h = createHarness();
  const stages = (await h.client.agentRegistry()).value.stages;
  const stage = stages.find((s) => s.kind === "llm")!;
  render(
    <StudioProvider client={h.client}>
      <RegistryEditor stage={stage} stages={stages} locale="en" onSelectStage={() => {}} />
    </StudioProvider>,
  );
  fireEvent.change(await screen.findByLabelText("Prompt"), { target: { value: "Changed" } });
  fireEvent.click(screen.getByRole("button", { name: "Save draft" }));
  const discard = await screen.findByRole("button", { name: "Discard draft" });
  expect(discard).toHaveClass("border");
  fireEvent.click(discard);
  expect(screen.getByRole("dialog")).toHaveTextContent(
    "The changes of this draft are deleted. The version in use stays.",
  );
});

it("edits a saved draft with its current revision", async () => {
  const h = createHarness();
  const stages = (await h.client.agentRegistry()).value.stages;
  const stage = stages.find((s) => s.kind === "llm")!;
  const original = h.client.editDraft;
  let revision: number | undefined;
  h.client.editDraft = async (input) => {
    revision = input.revision;
    return original(input);
  };
  render(
    <StudioProvider client={h.client}>
      <RegistryEditor stage={stage} stages={stages} locale="en" onSelectStage={() => {}} />
    </StudioProvider>,
  );
  const prompt = await screen.findByLabelText("Prompt");
  fireEvent.change(prompt, { target: { value: "First" } });
  fireEvent.click(screen.getByRole("button", { name: "Save draft" }));
  await screen.findByRole("button", { name: "Check" });
  const draft = (await h.client.agentDrafts()).items[0];
  fireEvent.change(prompt, { target: { value: "Second" } });
  fireEvent.click(screen.getByRole("button", { name: "Save draft" }));
  await waitFor(() => expect(revision).toBe(draft.revision));
  expect((await h.client.agentDraft(draft.id)).changes.prompts?.[stage.id]).toBe("Second");
});

it.each([
  ["draft_closed", "The draft is no longer available."],
  ["prompt_secret", "The prompt may contain a secret."],
  ["unexpected_code", "The command failed. Try again."],
])("shows a plain message for the %s error", async (code, text) => {
  const h = createHarness();
  const stages = (await h.client.agentRegistry()).value.stages;
  const stage = stages.find((s) => s.kind === "llm")!;
  h.client.createDraft = async () => ({ kind: "refused", code });
  render(
    <StudioProvider client={h.client}>
      <RegistryEditor stage={stage} stages={stages} locale="en" onSelectStage={() => {}} />
    </StudioProvider>,
  );
  fireEvent.change(await screen.findByLabelText("Prompt"), { target: { value: "Changed" } });
  fireEvent.click(screen.getByRole("button", { name: "Save draft" }));
  expect(await screen.findByRole("alert")).toHaveTextContent(text);
});

it("shows a failed check", async () => {
  const h = createHarness();
  const stages = (await h.client.agentRegistry()).value.stages;
  const stage = stages.find((s) => s.kind === "llm")!;
  const original = h.client.agentDraft;
  h.client.agentDraft = async (id) => {
    const draft = await original(id);
    if (draft.checkResult) draft.checkResult = { checks: [{ code: "base_current", passed: false }] };
    return draft;
  };
  render(
    <StudioProvider client={h.client}>
      <RegistryEditor stage={stage} stages={stages} locale="en" onSelectStage={() => {}} />
    </StudioProvider>,
  );
  fireEvent.change(await screen.findByLabelText("Prompt"), { target: { value: "Changed" } });
  fireEvent.click(screen.getByRole("button", { name: "Save draft" }));
  fireEvent.click(await screen.findByRole("button", { name: "Check" }));
  expect(await screen.findByText("Failed")).toBeVisible();
  expect(screen.getByText("Check finished. See the result in Draft.")).toBeVisible();
});

it("rebases a draft whose base is no longer effective", async () => {
  const h = createHarness();
  const stages = (await h.client.agentRegistry()).value.stages;
  const stage = stages.find((s) => s.kind === "llm")!;
  await h.client.createDraft({
    stageId: stage.id,
    changes: { prompts: { [stage.id]: "Changed" } },
    key: crypto.randomUUID(),
  });
  const original = h.client.agentDraft;
  let rebased = false;
  h.client.agentDraft = async (id) => ({ ...(await original(id)), baseEffective: rebased });
  const rebase = h.client.rebaseDraft;
  h.client.rebaseDraft = async (input) => {
    const result = await rebase(input);
    rebased = true;
    return result;
  };
  render(
    <StudioProvider client={h.client}>
      <RegistryEditor stage={stage} stages={stages} locale="en" onSelectStage={() => {}} />
    </StudioProvider>,
  );
  fireEvent.click(await screen.findByRole("button", { name: "Review on the new base" }));
  expect(await screen.findByText("Draft moved to the new base. Check it again.")).toBeVisible();
  expect(rebased).toBe(true);
});

it("links to another stage with a draft of the same role", async () => {
  const h = createHarness();
  const stages = (await h.client.agentRegistry()).value.stages;
  const stage = stages.find(
    (s) =>
      s.kind === "llm" &&
      stages.some((other) => other.id !== s.id && other.role === s.role && other.kind === "llm"),
  )!;
  const other = stages.find((s) => s.id !== stage.id && s.role === stage.role && s.kind === "llm")!;
  await h.client.createDraft({
    stageId: other.id,
    changes: { prompts: { [other.id]: "Changed" } },
    key: crypto.randomUUID(),
  });
  h.client.createDraft = async () => ({ kind: "conflict", code: "draft_exists" });
  let selected = "";
  render(
    <StudioProvider client={h.client}>
      <RegistryEditor
        stage={stage}
        stages={stages}
        locale="en"
        onSelectStage={(id) => {
          selected = id;
        }}
      />
    </StudioProvider>,
  );
  fireEvent.change(await screen.findByLabelText("Prompt"), { target: { value: "Changed" } });
  fireEvent.click(screen.getByRole("button", { name: "Save draft" }));
  const alert = await screen.findByRole("alert");
  fireEvent.click(within(alert).getByRole("button"));
  expect(selected).toBe(other.id);
});

it.each(["stale", "release_receipt_missing", "lost"])("handles approval response %s", async (mode) => {
  const h = createHarness();
  const stages = (await h.client.agentRegistry()).value.stages;
  const stage = stages.find((s) => s.kind === "llm")!;
  const keys: string[] = [];
  let refreshed = 0;
  h.client.activateDraft = async (input) => {
    keys.push(input.key);
    if (mode === "stale") return { kind: "stale", currentRevision: 2 };
    if (mode === "release_receipt_missing") return { kind: "refused", code: mode };
    return keys.length === 1
      ? { kind: "result_unknown" }
      : { kind: "refused", code: "release_receipt_missing" };
  };
  render(
    <StudioProvider client={h.client}>
      <RegistryEditor
        stage={stage}
        stages={stages}
        locale="en"
        pointerRevision={1}
        onSelectStage={() => {}}
        onApproved={async () => {
          refreshed++;
        }}
      />
    </StudioProvider>,
  );
  const prompt = await screen.findByLabelText("Prompt");
  fireEvent.change(prompt, { target: { value: `${(prompt as HTMLTextAreaElement).value} updated` } });
  fireEvent.click(screen.getByRole("button", { name: "Save draft" }));
  fireEvent.click(await screen.findByRole("button", { name: "Check" }));
  fireEvent.change(await screen.findByLabelText("Reason"), { target: { value: "Reviewed" } });
  fireEvent.click(screen.getByLabelText("I approve this draft without an evaluation."));
  fireEvent.click(screen.getByRole("button", { name: /Approve version/ }));
  if (mode === "stale") {
    expect(
      await screen.findByText("The draft or the version in use changed. Review it and approve again."),
    ).toBeVisible();
    expect(refreshed).toBe(1);
  } else {
    if (mode === "lost") {
      fireEvent.click(await screen.findByRole("button", { name: "Send again" }));
      await waitFor(() => expect(keys).toHaveLength(2));
      expect(keys[0]).toBe(keys[1]);
    }
    expect(await screen.findByText(activationProblem("release_receipt_missing", "en"))).toBeVisible();
    expect(screen.getByLabelText("Reason")).toHaveValue("Reviewed");
  }
});

it("starts with confirmation and stops asking once an evaluation exists", async () => {
  const h = createHarness();
  const stages = (await h.client.agentRegistry()).value.stages;
  const stage = stages.find((s) => s.kind === "llm")!;
  const sent: boolean[] = [];
  h.client.activateDraft = async (input) => {
    sent.push(input.confirmUnevaluated ?? false);
    if (sent.length === 1) return { kind: "refused", code: "evaluation_exists" };
    return { kind: "refused", code: "release_receipt_missing" };
  };
  render(
    <StudioProvider client={h.client}>
      <RegistryEditor
        stage={stage}
        stages={stages}
        locale="en"
        pointerRevision={1}
        onSelectStage={() => {}}
      />
    </StudioProvider>,
  );
  const prompt = await screen.findByLabelText("Prompt");
  fireEvent.change(prompt, { target: { value: `${(prompt as HTMLTextAreaElement).value} updated` } });
  fireEvent.click(screen.getByRole("button", { name: "Save draft" }));
  fireEvent.click(await screen.findByRole("button", { name: "Check" }));
  fireEvent.change(await screen.findByLabelText("Reason"), { target: { value: "Reviewed" } });
  const box = screen.getByLabelText("I approve this draft without an evaluation.");
  fireEvent.click(box);
  fireEvent.click(screen.getByRole("button", { name: /Approve version/ }));
  await waitFor(() => expect(box).not.toBeInTheDocument());
  fireEvent.click(screen.getByRole("button", { name: /Approve version/ }));
  await waitFor(() => expect(sent).toEqual([true, false]));
});

it("shows confirmation before approval and focuses release guidance beside the button", async () => {
  const h = createHarness();
  const stages = (await h.client.agentRegistry()).value.stages;
  const stage = stages.find((s) => s.kind === "llm")!;
  h.client.activateDraft = async () => ({ kind: "refused", code: "release_receipt_missing" });
  render(
    <StudioProvider client={h.client}>
      <RegistryEditor
        stage={stage}
        stages={stages}
        locale="en"
        pointerRevision={1}
        onSelectStage={() => {}}
      />
    </StudioProvider>,
  );
  const prompt = await screen.findByLabelText("Prompt");
  fireEvent.change(prompt, { target: { value: `${(prompt as HTMLTextAreaElement).value} updated` } });
  fireEvent.click(screen.getByRole("button", { name: "Save draft" }));
  fireEvent.click(await screen.findByRole("button", { name: "Check" }));
  fireEvent.change(await screen.findByLabelText("Reason"), { target: { value: "Reviewed" } });
  fireEvent.click(screen.getByLabelText("I approve this draft without an evaluation."));
  const button = screen.getByRole("button", { name: /Approve version/ });
  fireEvent.click(button);
  const alert = await screen.findByRole("alert");
  await waitFor(() => expect(alert).toHaveFocus());
  expect(alert.parentElement).toContainElement(button);
  expect(within(alert).getByRole("link", { name: /Evaluations/ })).toHaveAttribute("href", "/evaluations");
});

it("focuses a save network error next to the action buttons", async () => {
  const h = createHarness();
  const stages = (await h.client.agentRegistry()).value.stages;
  const stage = stages.find((s) => s.kind === "llm")!;
  h.client.createDraft = async () => {
    throw new Error("network");
  };
  render(
    <StudioProvider client={h.client}>
      <RegistryEditor stage={stage} stages={stages} locale="en" onSelectStage={() => {}} />
    </StudioProvider>,
  );
  fireEvent.change(await screen.findByLabelText("Prompt"), { target: { value: "Changed" } });
  const button = screen.getByRole("button", { name: "Save draft" });
  fireEvent.click(button);
  const alert = await screen.findByRole("alert");
  await waitFor(() => expect(alert).toHaveFocus());
  expect(alert.parentElement).toContainElement(button);
  expect(screen.getAllByRole("alert")).toHaveLength(1);
});
