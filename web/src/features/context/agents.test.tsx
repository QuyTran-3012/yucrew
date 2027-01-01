import { render, screen, within, fireEvent, waitFor } from "@testing-library/react";
import { it, expect } from "vitest";
import { LocaleProvider } from "@/lib/i18n/provider";
import { StudioProvider } from "@/lib/studio-provider";
import { createHarness } from "@/lib/fixture/test-harness";
import { registry, stageLabel } from "@/lib/registry";
import { Agents } from "./agents";
import { roleNames } from "./messages";
import { RegistryDetails } from "./registry-details";

it("groups every stage and navigates with the URL", async () => {
  const h = createHarness();
  const stages = (await h.client.agentRegistry()).value.stages;
  history.replaceState(null, "", "/workspace/agents?other=yes&stage=unknown");
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <Agents />
      </StudioProvider>
    </LocaleProvider>,
  );
  const list = await screen.findByRole("navigation", { name: "Stages" });
  for (const stage of stages)
    expect(
      within(list).getByRole("button", { name: new RegExp(`${stageLabel(stage.id, "en")}(?! review)`) }),
    ).toBeInTheDocument();
  expect(within(list).getAllByRole("button")).toHaveLength(stages.length);
  for (const stage of stages) {
    const button = within(list).getByRole("button", {
      name: new RegExp(`${stageLabel(stage.id, "en")}(?! review)`),
    });
    const group = button.closest("section")!;
    const expected =
      stage.kind === "llm"
        ? (roleNames[stage.role]?.[0] ?? stage.role)
        : stage.kind === "gate"
          ? "Your approval"
          : "Run by code";
    expect(within(group).getByRole("heading")).toHaveTextContent(expected);
  }
  expect(await screen.findByText("What you can change")).toBeVisible();
  const code = stages.find((stage) => stage.kind === "deterministic")!;
  fireEvent.click(
    within(list).getByRole("button", { name: new RegExp(`${stageLabel(code.id, "en")}(?! review)`) }),
  );
  expect(location.search).toContain(`stage=${code.id}`);
  expect(location.search).toContain("other=yes");
  expect(screen.getByText("This step changes only with a YuCrew release.")).toBeVisible();
});

it("shows settings, safety, skills and fixed stages", async () => {
  history.replaceState(null, "", "/workspace/agents");
  const h = createHarness();
  const stages = (await h.client.agentRegistry()).value.stages;
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <Agents />
      </StudioProvider>
    </LocaleProvider>,
  );
  expect(await screen.findByText("What you can change")).toBeVisible();
  expect(screen.getByText("Safety settings")).toBeVisible();
  expect(screen.getByText(/Not installed: its folder is not set up on this machine/)).toBeVisible();
  const readStage = stages.find((s) =>
    s.settings?.skills.some((skill) => skill.available && !skill.enabled),
  )!;
  fireEvent.click(
    within(screen.getByRole("navigation", { name: "Stages" })).getByRole("button", {
      name: new RegExp(stageLabel(readStage.id, "en")),
    }),
  );
  expect(await screen.findByText(/Sample skill used by the demo data/)).toBeVisible();
  const nav = screen.getByRole("navigation", { name: "Stages" });
  const code = stages.find((s) => s.id === "verify")!;
  fireEvent.click(within(nav).getByRole("button", { name: stageLabel(code.id, "en") }));
  expect(screen.getByText("Runs the build, types, lint and tests in a sandbox.")).toBeVisible();
  const gate = stages.find((s) => s.id === "gate_plan")!;
  fireEvent.click(within(nav).getByRole("button", { name: stageLabel(gate.id, "en") }));
  expect(screen.getByText("No code is written before you approve the plan.")).toBeVisible();
  expect(screen.getByRole("link", { name: "Open Approvals" })).toHaveAttribute("href", "/approvals");
  history.replaceState(null, "", "?stage=verify");
  fireEvent.popState(window);
  expect(screen.getByText("Runs the build, types, lint and tests in a sandbox.")).toBeVisible();
});

it("shows warnings and Vietnamese labels", async () => {
  localStorage.setItem("aegisflow.locale", "vi");
  history.replaceState(null, "", "/workspace/agents");
  const h = createHarness();
  const result = await h.client.agentRegistry();
  result.value.baseChanged = true;
  result.value.stages.find((s) => s.kind === "llm")!.contentMissing = true;
  h.client.agentRegistry = async () => result;
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <Agents />
      </StudioProvider>
    </LocaleProvider>,
  );
  expect(await screen.findByText("Bản gốc đã đổi. Request mới chờ bạn xem lại.")).toBeVisible();
  expect(screen.getByText("Số phiên bản có thể chưa đầy đủ.")).toBeVisible();
  expect(screen.getByText("Cài đặt an toàn")).toBeVisible();
  localStorage.clear();
});

it.each([
  ["context_config_unavailable", "Agent and skill configuration is unavailable on the server."],
  ["snapshot_missing", "New requests wait until this is solved."],
  ["other_error", "Could not load the registry."],
])("handles %s and retries", async (code, message) => {
  const h = createHarness();
  const original = h.client.agentRegistry;
  let calls = 0;
  h.client.agentRegistry = async () => {
    if (!calls++) throw new Error(code);
    return original();
  };
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <Agents />
      </StudioProvider>
    </LocaleProvider>,
  );
  expect(screen.getByRole("status")).toHaveTextContent("Loading");
  expect(await screen.findByText(message, { exact: false })).toBeVisible();
  fireEvent.click(screen.getByRole("button", { name: "Try again" }));
  expect(await screen.findByText("What you can change")).toBeVisible();
});

it("fixture follows workflow definition order", async () => {
  const stages = (await createHarness().client.agents()).stages;
  const order = [
    ...new Set(
      Object.values(registry.workflows)
        .flatMap((w) => [
          ...w.planning,
          ...(w.after_plan ?? []),
          ...w.design.stages,
          ...w.per_task,
          w.final.prepare,
          ...w.final.stages,
        ])
        .filter((id) => id in registry.stages),
    ),
  ];
  expect(stages.map((stage) => stage.id)).toEqual(order);
});

it("describes the safety limits from their values and keeps an unknown value readable", async () => {
  const stages = (await createHarness().client.agentRegistry()).value.stages;
  const value = (name: string) => screen.getByText(name, { selector: "dt" }).nextElementSibling;
  const edit = stages.find((s) => s.id === "implement")!;
  const wrap = (stage: typeof edit, locale: "en" | "vi") => (
    <LocaleProvider>
      <StudioProvider client={createHarness().client}>
        <RegistryDetails stage={stage} locale={locale} />
      </StudioProvider>
    </LocaleProvider>
  );
  const { rerender } = render(wrap(edit, "en"));
  expect(value("File access")).toHaveTextContent("Writes in a separate copy, only files the plan allows");
  expect(value("Network")).toHaveTextContent("Model provider only");
  expect(value("Tools")).toHaveTextContent("Read, edit, run allowed commands");
  expect(value("Must hand over")).toHaveTextContent("diff, handoff");
  rerender(
    wrap(
      stages.find((s) => s.id === "review")!,
      "vi",
    ),
  );
  expect(value("Quyền file")).toHaveTextContent("Đọc mã, chỉ ghi kết quả");
  expect(value("Mạng")).toHaveTextContent("Chỉ tới nhà cung cấp model");
  const odd = {
    ...edit,
    readOnly: { ...edit.readOnly, write: "new_mode", network: "open_net", tools: ["teleport"] },
  };
  rerender(wrap(odd as typeof edit, "en"));
  expect(value("File access")).toHaveTextContent("new_mode");
  expect(value("Network")).toHaveTextContent("open_net");
  expect(value("Tools")).toHaveTextContent("teleport");
});

it("asks before leaving unsaved edits for another stage", async () => {
  history.replaceState(null, "", "/workspace/agents");
  const h = createHarness();
  const stages = (await h.client.agentRegistry()).value.stages;
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <Agents />
      </StudioProvider>
    </LocaleProvider>,
  );
  fireEvent.change(await screen.findByLabelText("Prompt"), { target: { value: "Unsaved text" } });
  const other = stages.find((s) => s.kind === "deterministic")!;
  fireEvent.click(
    within(screen.getByRole("navigation", { name: "Stages" })).getByRole("button", {
      name: stageLabel(other.id, "en"),
    }),
  );
  expect(screen.getByRole("dialog")).toHaveTextContent("Leave unsaved changes?");
  fireEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Cancel" }));
  expect(screen.getByLabelText("Prompt")).toHaveValue("Unsaved text");
});

it("guards an internal link and keeps edits when cancelled", async () => {
  history.replaceState(null, "", "/workspace/agents");
  const h = createHarness();
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <Agents />
        <a href="/side-destination">Side link</a>
      </StudioProvider>
    </LocaleProvider>,
  );
  fireEvent.change(await screen.findByLabelText("Prompt"), { target: { value: "Unsaved" } });
  fireEvent.click(screen.getByRole("link", { name: "Side link" }));
  expect(screen.getByRole("dialog")).toHaveTextContent("Leave unsaved changes?");
  fireEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Cancel" }));
  expect(location.pathname).toBe("/workspace/agents");
  expect(screen.getByLabelText("Prompt")).toHaveValue("Unsaved");
});

it("guards history navigation and restores the address on cancel", async () => {
  history.replaceState(null, "", "/workspace/agents?stage=previous");
  history.pushState(null, "", "/workspace/agents");
  const h = createHarness();
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <Agents />
      </StudioProvider>
    </LocaleProvider>,
  );
  fireEvent.change(await screen.findByLabelText("Prompt"), { target: { value: "Unsaved" } });
  history.back();
  const dialog = await screen.findByRole("dialog");
  expect(location.search).toBe("");
  fireEvent.click(within(dialog).getByRole("button", { name: "Cancel" }));
  expect(screen.getByLabelText("Prompt")).toHaveValue("Unsaved");
});

it("continues history navigation after Leave", async () => {
  history.replaceState(null, "", "/workspace/agents?stage=previous");
  history.pushState(null, "", "/workspace/agents");
  const h = createHarness();
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <Agents />
      </StudioProvider>
    </LocaleProvider>,
  );
  fireEvent.change(await screen.findByLabelText("Prompt"), { target: { value: "Unsaved" } });
  history.back();
  const dialog = await screen.findByRole("dialog");
  fireEvent.click(within(dialog).getByRole("button", { name: "Leave" }));
  await waitFor(() => expect(location.search).toBe("?stage=previous"));
  expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
});

it("continues an internal link after Leave", async () => {
  history.replaceState(null, "", "/workspace/agents");
  const h = createHarness();
  let navigations = 0;
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <Agents />
        <a
          href="/side-destination"
          onClick={(event) => {
            event.preventDefault();
            navigations++;
          }}
        >
          Side link
        </a>
      </StudioProvider>
    </LocaleProvider>,
  );
  fireEvent.change(await screen.findByLabelText("Prompt"), { target: { value: "Unsaved" } });
  fireEvent.click(screen.getByRole("link", { name: "Side link" }));
  expect(navigations).toBe(0);
  fireEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Leave" }));
  expect(navigations).toBe(1);
  expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
});

it("guards forward navigation and follows it after Leave", async () => {
  history.replaceState(null, "", "/workspace/agents");
  history.pushState(null, "", "/workspace/agents?stage=forward");
  await new Promise<void>((resolve) => {
    window.addEventListener("popstate", () => resolve(), { once: true });
    history.back();
  });
  const h = createHarness();
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <Agents />
      </StudioProvider>
    </LocaleProvider>,
  );
  fireEvent.change(await screen.findByLabelText("Prompt"), { target: { value: "Unsaved" } });
  history.forward();
  const dialog = await screen.findByRole("dialog");
  expect(location.search).toBe("");
  fireEvent.click(within(dialog).getByRole("button", { name: "Leave" }));
  await waitFor(() => expect(location.search).toBe("?stage=forward"));
});

it("keeps registry sections in the address and guards unsaved settings", async () => {
  history.replaceState(null, "", "/workspace/agents");
  const h = createHarness();
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <Agents />
      </StudioProvider>
    </LocaleProvider>,
  );
  fireEvent.change(await screen.findByLabelText("Prompt"), { target: { value: "Unsaved text" } });
  fireEvent.click(screen.getByRole("button", { name: "History" }));
  expect(screen.getByRole("dialog")).toHaveTextContent("Leave unsaved changes?");
  fireEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Leave" }));
  expect(location.search).toContain("tab=history");
  expect(screen.getByRole("button", { name: "History" })).toHaveAttribute("aria-pressed", "true");
});

it("checks and approves with early confirmation while retaining the reason and refreshing the version", async () => {
  history.replaceState(null, "", "/workspace/agents");
  const h = createHarness();
  const stage = (await h.client.agentRegistry()).value.stages.find((s) => s.kind === "llm")!;
  const version = (stage.versionNumber ?? 0) + 1;
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <Agents />
      </StudioProvider>
    </LocaleProvider>,
  );
  const prompt = await screen.findByLabelText("Prompt");
  const updated = `${(prompt as HTMLTextAreaElement).value} updated`;
  fireEvent.change(prompt, { target: { value: updated } });
  fireEvent.click(screen.getByRole("button", { name: "Save draft" }));
  fireEvent.click(await screen.findByRole("button", { name: "Check" }));
  const reason = await screen.findByLabelText("Reason");
  fireEvent.change(reason, { target: { value: "Reviewed changes" } });
  const approve = screen.getByRole("button", { name: `Approve version ${version}` });
  fireEvent.change(prompt, { target: { value: "Unsaved" } });
  expect(approve).toBeDisabled();
  fireEvent.change(prompt, { target: { value: updated } });
  fireEvent.click(await screen.findByLabelText("I approve this draft without an evaluation."));
  expect(reason).toHaveValue("Reviewed changes");
  fireEvent.click(approve);
  expect(await screen.findByText(`Version ${version} is in use for new requests.`)).toBeVisible();
  expect(screen.getByText(new RegExp(`Version ${version} in use`))).toBeVisible();
  expect(prompt).toHaveValue(updated);
  expect(screen.getByRole("button", { name: "Save draft" })).toBeDisabled();
});

it("shows an unavailable agent version and a link to review it", async () => {
  const h = createHarness({ agentVersionState: "snapshot_incompatible" });
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <Agents />
      </StudioProvider>
    </LocaleProvider>,
  );
  expect(
    await screen.findByText(
      "The active agent version cannot run with this version of YuCrew. New requests will be blocked.",
    ),
  ).toBeVisible();
  expect(screen.getByText("snapshot_incompatible")).toBeVisible();
  expect(screen.getByRole("link", { name: "Review agent version" })).toHaveAttribute(
    "href",
    "/workspace/agents",
  );
});

it("shows the version notice in Vietnamese", async () => {
  localStorage.setItem("aegisflow.locale", "vi");
  const h = createHarness({ agentVersionState: "snapshot_incompatible" });
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <Agents />
      </StudioProvider>
    </LocaleProvider>,
  );
  expect(
    await screen.findByText(
      "Phiên bản agent đang dùng không chạy được với bản YuCrew này. Yêu cầu mới sẽ bị chặn.",
    ),
  ).toBeVisible();
  expect(screen.getByRole("link", { name: "Xem phiên bản agent" })).toBeVisible();
});
