import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, expect, it } from "vitest";
import { apiError } from "@/lib/api/errors";
import { createHarness } from "@/lib/fixture/test-harness";
import { LocaleProvider } from "@/lib/i18n/provider";
import { StudioProvider } from "@/lib/studio-provider";
import { affectedRows } from "./affected";
import { AccountOff } from "@/features/runtime/account-off";
import { Assignments } from "./assignments";

type Client = ReturnType<typeof createHarness>["client"];
const show = (client: Client) =>
  render(
    <LocaleProvider>
      <StudioProvider client={client}>
        <Assignments />
      </StudioProvider>
    </LocaleProvider>,
  );
const planner = () => screen.getByRole("region", { name: "Planner" });
async function assign(client: Client, item: string, choices: { accountId: string; model: string }[]) {
  const row = (await client.assignments()).rows.find((r) => r.scope === "role" && r.item === item)!;
  expect((await client.setAssignment({ ...row, choices }, "key")).kind).toBe("recorded");
}
beforeEach(() => localStorage.setItem("aegisflow.locale", "en"));
afterEach(() => {
  cleanup();
  localStorage.clear();
});

it("saves an ordered list, shows what runs next and goes back to automatic", async () => {
  const user = userEvent.setup();
  const { client } = createHarness();
  show(client);
  await screen.findByRole("heading", { name: "Request stages" });
  expect(within(planner()).getByText("Automatic")).toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: "Change: Planner" }));
  await user.selectOptions(screen.getByLabelText("Choice 1"), "Claude · sample-cheap");
  await user.click(screen.getByRole("button", { name: "Add a choice" }));
  await user.selectOptions(screen.getByLabelText("Choice 2"), "Codex · sample-strong");
  await user.click(screen.getByRole("button", { name: "Move up 2" }));
  await user.click(screen.getByRole("button", { name: "Save" }));
  expect(await screen.findByText("Saved. Applies from the next stage.")).toBeInTheDocument();
  const row = (await client.assignments()).rows.find((r) => r.item === "planner")!;
  expect(row.choices.map((c) => [c.accountId, c.model])).toEqual([
    ["codex-1", "sample-strong"],
    ["claude-1", "sample-cheap"],
  ]);
  expect(within(planner()).getByText("Set by you")).toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: "Change: Planner" }));
  await user.click(screen.getByRole("button", { name: "Back to automatic" }));
  await waitFor(() => expect(within(planner()).getByText("Automatic")).toBeInTheDocument());
});

it("saves and reopens per choice reasoning effort while keeping it with reordered rows", async () => {
  const user = userEvent.setup();
  const { client } = createHarness();
  show(client);
  await user.click(await screen.findByRole("button", { name: "Change: Planner" }));
  await user.selectOptions(screen.getByLabelText("Choice 1"), "Claude · sample-strong");
  await user.selectOptions(screen.getByLabelText("Reasoning effort 1"), "high");
  await user.click(screen.getByRole("button", { name: "Add a choice" }));
  await user.selectOptions(screen.getByLabelText("Choice 2"), "Codex · sample-strong");
  await user.selectOptions(screen.getByLabelText("Reasoning effort 2"), "medium");
  await user.click(screen.getByRole("button", { name: "Move up 2" }));
  await user.click(screen.getByRole("button", { name: "Save" }));

  const row = (await client.assignments()).rows.find((r) => r.item === "planner")!;
  expect(row.choices.map(({ accountId, model, effort }) => [accountId, model, effort])).toEqual([
    ["codex-1", "sample-strong", "medium"],
    ["claude-1", "sample-strong", "high"],
  ]);
  expect(within(planner()).getByText("sample-strong · Medium")).toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: "Change: Planner" }));
  expect(screen.getByLabelText("Reasoning effort 1")).toHaveValue("medium");
  expect(screen.getByLabelText("Reasoning effort 2")).toHaveValue("high");
});

it("sends the CLI default without an effort field and clears effort when changing to Haiku", async () => {
  const user = userEvent.setup();
  const { client } = createHarness();
  const sends: unknown[] = [];
  const real = client.setAssignment;
  client.setAssignment = async (body, key) => {
    sends.push(body.choices);
    return real(body, key);
  };
  show(client);
  await user.click(await screen.findByRole("button", { name: "Change: Planner" }));
  await user.selectOptions(screen.getByLabelText("Choice 1"), "Claude · sample-strong");
  await user.click(screen.getByRole("button", { name: "Save" }));
  expect(sends[0]).toEqual([{ accountId: "claude-1", model: "sample-strong" }]);

  await user.click(screen.getByRole("button", { name: "Change: Planner" }));
  await user.selectOptions(screen.getByLabelText("Reasoning effort 1"), "high");
  await user.selectOptions(screen.getByLabelText("Choice 1"), "Claude · claude-haiku-4");
  expect(screen.getByLabelText("Reasoning effort 1")).toBeDisabled();
  await user.click(screen.getByRole("button", { name: "Save" }));
  expect(sends[1]).toEqual([{ accountId: "claude-1", model: "claude-haiku-4" }]);
});

it("cannot pick the same account and model twice", async () => {
  const user = userEvent.setup();
  const { client } = createHarness();
  show(client);
  await user.click(await screen.findByRole("button", { name: "Change: Planner" }));
  await user.selectOptions(screen.getByLabelText("Choice 1"), "Codex · sample-strong");
  await user.click(screen.getByRole("button", { name: "Add a choice" }));
  expect(
    within(screen.getByLabelText("Choice 2")).getByRole("option", { name: "Codex · sample-strong" }),
  ).toBeDisabled();
  expect(screen.getByRole("button", { name: "Add a choice" })).toBeDisabled();
});

it("keeps a choice that was turned off visible with its reason", async () => {
  const user = userEvent.setup();
  const { client } = createHarness();
  await assign(client, "planner", [
    { accountId: "codex-1", model: "sample-strong" },
    { accountId: "claude-1", model: "sample-strong" },
  ]);
  const codex = (await client.accounts()).clis[1].accounts[0];
  await client.allowModel({ ...codex, model: "sample-strong", allowed: false }, "key");
  show(client);
  await screen.findByRole("heading", { name: "Request stages" });
  expect(within(planner()).getByText(/Skipped Codex: model is turned off/)).toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: "Change: Planner" }));
  expect(within(screen.getByLabelText("Choice 1")).getByRole("option", { selected: true })).toHaveTextContent(
    "Codex · sample-strong (Model is turned off)",
  );
});

it("sets one stage apart from its role and always shows it", async () => {
  const user = userEvent.setup();
  const { client } = createHarness();
  show(client);
  await user.click((await screen.findAllByRole("button", { name: "Set each of the 2 stages" }))[0]);
  await user.click(screen.getByRole("button", { name: "Change: Intake" }));
  await user.selectOptions(screen.getByLabelText("Choice 1"), "Codex · sample-cheap");
  await user.click(screen.getByRole("button", { name: "Save" }));
  await screen.findByText("Saved. Applies from the next stage.");
  cleanup();
  show(client);
  expect(await screen.findByRole("button", { name: "Change: Intake" })).toBeInTheDocument();
  const rows = (await client.assignments()).rows;
  expect(rows.find((r) => r.item === "intake")!.source).toBe("stage");
  expect(rows.find((r) => r.item === "learn")!.source).toBe("automatic");
});

it("changes the models for Automatic and resets every list after asking", async () => {
  const user = userEvent.setup();
  const { client } = createHarness();
  await assign(client, "reviewer", [{ accountId: "codex-1", model: "sample-cheap" }]);
  show(client);
  await user.click(await screen.findByRole("button", { name: "Change: Models for Automatic" }));
  await user.selectOptions(screen.getByLabelText("Codex, light work"), "sample-strong");
  await user.click(screen.getByRole("button", { name: "Save" }));
  await waitFor(async () =>
    expect(
      (await client.assignments()).automatic.find((a) => a.cli === "codex" && a.tier === "cheap"),
    ).toMatchObject({ model: "sample-strong", source: "owner" }),
  );
  await user.click(await screen.findByRole("button", { name: "Reset all to automatic" }));
  const dialog = screen.getByRole("dialog");
  expect(dialog).toHaveTextContent("1 list you set will be removed");
  await user.click(within(dialog).getByRole("button", { name: "Reset all to automatic" }));
  expect(await screen.findByText("Everything is automatic again.")).toBeInTheDocument();
  expect((await client.assignments()).rows.every((r) => r.revision === 0)).toBe(true);
});

it("warns about one model for writing and reviewing", async () => {
  const { client } = createHarness();
  await assign(client, "reviewer", [{ accountId: "codex-1", model: "sample-cheap" }]);
  show(client);
  expect(await screen.findByText("The developer and the reviewer use the same model")).toBeInTheDocument();
});

it("reports a conflicting change and a lost answer without claiming success", async () => {
  const user = userEvent.setup();
  const { client } = createHarness();
  const real = client.setAssignment;
  client.setAssignment = async () => ({ kind: "stale" });
  show(client);
  const save = async () => {
    await user.click(await screen.findByRole("button", { name: "Change: Planner" }));
    await user.selectOptions(screen.getByLabelText("Choice 1"), "Codex · sample-strong");
    await user.click(screen.getByRole("button", { name: "Save" }));
  };
  await save();
  expect(await screen.findByText(/Someone just changed this/)).toBeInTheDocument();
  client.setAssignment = async (...args) => {
    await real(...args);
    throw apiError("response_lost");
  };
  await save();
  expect(await screen.findByText(/It is not clear whether this was saved/)).toBeInTheDocument();
  expect(within(planner()).getByText("Set by you")).toBeInTheDocument();
});

it("tells a member that only the owner sees this page", async () => {
  const { client } = createHarness();
  client.assignments = async () => {
    throw apiError("missing");
  };
  show(client);
  expect(await screen.findByText(/Only the owner can see and change assignments/)).toBeInTheDocument();
});

it("finds the work affected by turning something off", async () => {
  const { client } = createHarness();
  await assign(client, "planner", [
    { accountId: "codex-1", model: "sample-strong" },
    { accountId: "claude-1", model: "sample-strong" },
  ]);
  const view = await client.assignments();
  const names = (id: string, model?: string) => affectedRows(view, id, model).map((r) => r.item);
  expect(names("codex-1", "sample-strong")).toEqual(["planner"]);
  expect(names("codex-1", "sample-cheap")).toEqual([]);
  expect(names("codex-1")).toEqual(["planner"]);
  // API chỉ trả danh sách đã lưu.
  await assign(client, "tester", [{ accountId: "claude-1", model: "sample-strong" }]);
  view.rows = (await client.assignments()).rows;
  expect(names("claude-1", "sample-strong")).toEqual(["planner", "tester"]);
});

it("keeps reset revisions fenced and automatic lists unstored", async () => {
  const { client } = createHarness();
  const before = await client.assignments();
  const row = before.rows.find((r) => r.scope === "role" && r.item === "planner")!;
  expect(row.choices).toEqual([]);
  await assign(client, "planner", [{ accountId: "codex-1", model: "sample-strong" }]);
  expect((await client.resetAssignments({ rows: [], etag: before.etag }, "reset-old")).kind).toBe("stale");
  const current = await client.assignments();
  const stored = current.rows.filter((r) => r.revision > 0);
  expect((await client.resetAssignments({ rows: stored, etag: current.etag }, "reset-new")).kind).toBe(
    "recorded",
  );
  expect((await client.assignments()).rows.find((r) => r.item === "planner")?.choices).toEqual([]);
});

it("rejects unavailable models and unknown accounts like the server", async () => {
  const { client } = createHarness();
  const row = (await client.assignments()).rows.find((r) => r.item === "planner")!;
  expect(
    await client.setAssignment({ ...row, choices: [{ accountId: "absent", model: "sample-strong" }] }, "x"),
  ).toMatchObject({ kind: "refused", code: "unknown_account" });
  expect(
    await client.setAssignment({ ...row, choices: [{ accountId: "codex-1", model: "absent" }] }, "y"),
  ).toMatchObject({ kind: "refused", code: "model_not_allowed" });
});

it("shows all other AI work and lets the owner edit Manager", async () => {
  const user = userEvent.setup();
  const { client } = createHarness();
  show(client);
  expect(await screen.findByRole("heading", { name: "Other AI work" })).toBeInTheDocument();
  for (const name of ["Ask Manager", "Weekly report", "Find skills", "Manager fixes errors"]) {
    expect(screen.getByRole("button", { name: `Change: ${name}` })).toBeInTheDocument();
  }
  await user.click(screen.getByRole("button", { name: "Change: Manager fixes errors" }));
  expect(screen.getByRole("dialog")).toBeInTheDocument();
});

it.each(["en", "vi"])("shows the Manager explanation once in bold in %s", async (locale) => {
  localStorage.setItem("aegisflow.locale", locale);
  const { client } = createHarness();
  show(client);
  const text = locale === "vi" ? "làm theo luật trước" : "follows rules first";
  const explanation = await screen.findAllByText(new RegExp(text));
  expect(explanation).toHaveLength(1);
  expect(within(explanation[0]).getByText("Manager").tagName).toBe("STRONG");
  expect(within(explanation[0]).getByText("Ask Manager").tagName).toBe("STRONG");
});

it.each([
  ["en", ["Ask Manager", "Weekly report", "Find skills", "Manager fixes errors"]],
  ["vi", ["Hỏi Manager", "Báo cáo tuần", "Tìm skill", "Manager xử lý lỗi"]],
])("includes all work in affected names and reset in %s", async (locale, labels) => {
  const { rowName } = await import("./row-name");
  localStorage.setItem("aegisflow.locale", locale);
  const user = userEvent.setup();
  const { client } = createHarness();
  for (const item of ["ask", "report", "skill_search", "manager"]) {
    const row = (await client.assignments()).rows.find((r) => r.scope === "work" && r.item === item)!;
    expect(
      (
        await client.setAssignment(
          { ...row, choices: [{ accountId: "claude-1", model: "sample-strong" }] },
          `key-${item}`,
        )
      ).kind,
    ).toBe("recorded");
  }
  const view = await client.assignments();
  const affected = affectedRows(view, "claude-1", "sample-strong").filter((r) => r.scope === "work");
  expect(affected.map((r) => rowName(r, locale as "en" | "vi"))).toEqual(labels);
  render(
    <LocaleProvider>
      <AccountOff name="Claude" rows={affected} onClose={() => {}} onConfirm={() => {}} />
    </LocaleProvider>,
  );
  const warning = screen.getByRole("dialog");
  for (const label of labels) expect(within(warning).getByText(label, { exact: false })).toBeVisible();
  cleanup();
  show(client);
  await user.click(
    await screen.findByRole("button", {
      name: locale === "vi" ? "Trả tất cả về tự động" : "Reset all to automatic",
    }),
  );
  const dialog = screen.getByRole("dialog");
  expect(dialog).toHaveTextContent(locale === "vi" ? "4 danh sách" : "4 lists");
  await user.click(
    within(dialog).getByRole("button", {
      name: locale === "vi" ? "Trả tất cả về tự động" : "Reset all to automatic",
    }),
  );
  await waitFor(async () =>
    expect(
      (await client.assignments()).rows.filter((r) => r.scope === "work").every((r) => r.revision === 0),
    ).toBe(true),
  );
});
it("keeps the page title when assignments cannot load", async () => {
  const client = createHarness().client;
  client.assignments = async () => {
    throw Error("offline");
  };
  show(client);
  expect(await screen.findByRole("button", { name: /try again/i })).toBeVisible();
  expect(screen.getByRole("heading", { name: "Assignments" })).toBeVisible();
});

it.each([
  ["en", "The agent version in use was made by an older release", "Agent Registry."],
  ["vi", "Phiên bản agent đang dùng được tạo bởi bản phát hành cũ", "Kho agent."],
])("explains an unreadable agent version in %s", async (locale, sentence, link) => {
  localStorage.setItem("aegisflow.locale", locale);
  const client = createHarness().client;
  client.assignments = async () => {
    throw apiError("roles_unavailable");
  };
  show(client);
  expect(await screen.findByText(new RegExp(sentence))).toBeInTheDocument();
  expect(screen.getByRole("link", { name: link })).toHaveAttribute("href", "/workspace/agents");
});
