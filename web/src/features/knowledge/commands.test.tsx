import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import { beforeEach, describe, expect, it } from "vitest";
import type { KnowledgeAction, KnowledgeResult, StudioClient } from "@/lib/studio-client";
import { at, dialog, open, press } from "./test-support";

beforeEach(() => localStorage.clear());

/** Ghi lại mọi lệnh đã gửi; `answer` thay cho phản hồi nếu có. */
function spy(answer?: (input: KnowledgeAction) => Promise<KnowledgeResult> | undefined) {
  const sent: KnowledgeAction[] = [];
  const override = (client: StudioClient): Partial<StudioClient> => ({
    knowledgeCommand: (input) => {
      sent.push(input);
      return answer?.(input) ?? client.knowledgeCommand(input);
    },
  });
  return { sent, override };
}
const fields = () => ({
  title: screen.getByLabelText("Title"),
  text: screen.getByLabelText("Draft text"),
});

describe("knowledge commands", () => {
  it("edits, submits, approves, publishes with its own confirmation and revokes with a reason", async () => {
    const { sent, override } = spy();
    open(at("ks-conflict", "kv-conflict-1"), override);
    await press("Edit as new draft");
    fireEvent.change(fields().text, { target: { value: "Keep the failing test." } });
    await press("Save draft");
    expect(await screen.findByRole("button", { name: "Submit for approval" })).toBeInTheDocument();
    // Lưu xong chuyển sang bản mới, lời báo đi theo.
    expect(screen.getByText("Recorded.")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("link", { name: "Back to the source" }));
    fireEvent.click(await screen.findByRole("link", { name: "Version 1" }));
    expect(await screen.findByText("Version 1", { selector: "span" })).toBeInTheDocument();
    expect(screen.queryByText("Recorded.")).toBeNull();
    fireEvent.click(screen.getByRole("link", { name: "Back to the source" }));
    fireEvent.click(await screen.findByRole("link", { name: "Version 2" }));
    expect(await screen.findByRole("button", { name: "Submit for approval" })).toBeInTheDocument();
    expect(screen.queryByText("Recorded.")).toBeNull();
    expect(sent[0]).toMatchObject({ action: "draft", id: "ks-conflict", body: "Keep the failing test." });

    for (const [button, result] of [
      ["Submit for approval", "Waiting for approval"],
      ["Approve", "Approved, not published"],
    ]) {
      await press(button);
      const box = await dialog();
      expect(within(box).getByRole("heading")).toHaveTextContent(
        new RegExp(`${button}: Skip the failing test .*, version 2 \\([0-9a-f]{12}\\)`),
      );
      await press("Confirm", box);
      await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
      expect(await screen.findByText(result)).toBeInTheDocument();
    }

    await press("Publish");
    let box = await dialog();
    const accept = within(box).getByLabelText("Not measured; publish anyway");
    expect(accept).not.toBeChecked();
    await press("Confirm", box);
    expect(box).toHaveTextContent("Confirm that you want to publish without a measurement.");
    expect(sent.filter((x) => x.action === "publish")).toHaveLength(0);
    fireEvent.click(accept);
    await press("Confirm", box);
    expect(await screen.findByText("Published")).toBeInTheDocument();
    expect(sent.at(-1)).toMatchObject({ action: "publish", acceptUnmeasured: true, sourceRevision: 2 });

    await press("Revoke this version");
    box = await dialog();
    expect(box).toHaveTextContent("refuses the results of runs that are using it");
    expect(box).toHaveTextContent("Leaves running work alone.");
    for (const radio of within(box).getAllByRole("radio")) expect(radio).not.toBeChecked();
    await press("Confirm", box);
    expect(box).toHaveTextContent("Choose a reason.");
    fireEvent.click(within(box).getByRole("radio", { name: /Outdated/ }));
    await press("Confirm", box);
    expect(await screen.findByText("Revoked")).toBeInTheDocument();
    expect(sent.at(-1)).toMatchObject({ action: "revoke_version", reason: "outdated" });
  });

  it("says a shared copy needs a new approval and revokes a whole source", async () => {
    const { sent, override } = spy();
    open(at("ks-patch", "kv-patch-1"), override);
    await press("Share");
    const box = await dialog();
    expect(box).toHaveTextContent("A copy becomes a draft for all projects and has to be approved again.");
    await press("Confirm", box);
    await waitFor(() => expect(sent.at(-1)?.action).toBe("share"));
    fireEvent.click(await screen.findByRole("link", { name: "Back to the source" }));
    await press("Revoke the source");
    const revoke = await dialog();
    fireEvent.click(within(revoke).getByRole("radio", { name: /Rights problem/ }));
    await press("Confirm", revoke);
    expect(await screen.findByText("Revoked for rights reasons.")).toBeInTheDocument();
    expect(sent.at(-1)).toMatchObject({ action: "revoke_source", id: "ks-patch", reason: "rights" });
    expect(screen.queryByRole("button", { name: "Revoke the source" })).toBeNull();
  });

  it.each([
    ["not_pending", "This version is not waiting for approval."],
    ["revoked", "It has been revoked."],
    ["owner_required", "Only the owner can do this."],
    ["brand_new", "Refused for another reason (brand_new)."],
  ])("explains a refusal (%s)", async (code, text) => {
    const { override } = spy(async () => ({ kind: "refused", code }));
    open(at("ks-conflict", "kv-conflict-1"), override);
    await press("Approve");
    const box = await dialog();
    await press("Confirm", box);
    expect(await within(box).findByRole("alert")).toHaveTextContent(text);
  });

  it("says that a source without a stack cannot be indexed", async () => {
    const { override } = spy(async () => ({ kind: "refused", code: "index_failed" }));
    open(at("ks-patch", "kv-patch-1"), (client) => ({
      ...override(client),
      knowledgeSource: async (scope, id) => {
        const data = await client.knowledgeSource(scope, id);
        return { ...data, source: { ...data.source, stacks: [] } };
      },
    }));
    await press("Publish");
    const box = await dialog();
    fireEvent.click(within(box).getByLabelText("Not measured; publish anyway"));
    await press("Confirm", box);
    expect(await within(box).findByRole("alert")).toHaveTextContent("no run could receive it");
  });

  it("keeps the typed text when the answer is stale and sends the newest revision next", async () => {
    let first = true;
    const { sent, override } = spy(() => {
      if (!first) return undefined;
      first = false;
      return Promise.resolve({ kind: "stale" });
    });
    open(at("ks-conflict", "kv-conflict-1"), override);
    await press("Edit as new draft");
    fireEvent.change(fields().title, { target: { value: "My title" } });
    fireEvent.change(fields().text, { target: { value: "My careful text." } });
    await press("Save draft");
    expect(await screen.findByRole("alert")).toHaveTextContent("This changed while you were looking.");
    expect(fields().text).toHaveValue("My careful text.");
    expect(fields().title).toHaveValue("My title");
    await press("Save draft");
    expect(await screen.findByRole("button", { name: "Submit for approval" })).toBeInTheDocument();
    expect(sent).toHaveLength(2);
  });

  it("keeps the typed text and the key when the answer is lost", async () => {
    let first = true;
    const { sent, override } = spy(() => {
      if (!first) return undefined;
      first = false;
      return Promise.reject(new Error("response_lost"));
    });
    open(at("ks-conflict", "kv-conflict-1"), override);
    await press("Edit as new draft");
    fireEvent.change(fields().text, { target: { value: "Kept." } });
    await press("Save draft");
    expect(await screen.findByRole("alert")).toHaveTextContent("No answer came back.");
    expect(fields().text).toHaveValue("Kept.");
    await press("Send again");
    expect(await screen.findByRole("button", { name: "Submit for approval" })).toBeInTheDocument();
    expect(sent[1].idempotencyKey).toBe(sent[0].idempotencyKey);
  });

  it("sends a dialog command again with the same key after a lost answer", async () => {
    let first = true;
    const { sent, override } = spy(() => {
      if (!first) return undefined;
      first = false;
      return Promise.reject(new Error("response_lost"));
    });
    open(at("ks-conflict", "kv-conflict-1"), override);
    await press("Approve");
    const box = await dialog();
    await press("Confirm", box);
    expect(await within(box).findByRole("alert")).toHaveTextContent("No answer came back.");
    await press("Send again", box);
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(sent[1]).toEqual(sent[0]);
  });
});
