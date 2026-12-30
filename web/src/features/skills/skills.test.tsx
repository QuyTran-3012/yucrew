import type { SkillsResult } from "@/lib/skills";
import { render, screen, fireEvent } from "@testing-library/react";
import { beforeEach, expect, it, vi } from "vitest";
import { createHarness } from "@/lib/fixture/test-harness";
import { LocaleProvider } from "@/lib/i18n/provider";
import { StudioProvider } from "@/lib/studio-provider";
import { Skills } from "./skills";
beforeEach(() => history.replaceState(null, "", "/workspace/skills"));

it("loads the page and retries a failed read", async () => {
  const client = createHarness().client;
  const skills = vi
    .fn()
    .mockRejectedValueOnce(Error("offline"))
    .mockImplementation(() => client.skills(null));
  render(
    <LocaleProvider>
      <StudioProvider client={{ ...client, skills }}>
        <Skills />
      </StudioProvider>
    </LocaleProvider>,
  );
  fireEvent.click(await screen.findByRole("button", { name: /try again/i }));
  expect(await screen.findByRole("heading", { name: "Skills" })).toBeVisible();
  expect(skills).toHaveBeenCalledTimes(2);
});

it("shows the permission state without exposing a project", async () => {
  const client = { ...createHarness().client, skills: vi.fn().mockResolvedValue({ kind: "not_allowed" }) };
  render(
    <LocaleProvider>
      <StudioProvider client={client}>
        <Skills />
      </StudioProvider>
    </LocaleProvider>,
  );
  expect(await screen.findByRole("alert")).toHaveTextContent("Permission denied");
});

it("shows the skill list and switches views", async () => {
  const client = createHarness().client;
  render(
    <LocaleProvider>
      <StudioProvider client={client}>
        <Skills />
      </StudioProvider>
    </LocaleProvider>,
  );
  expect(await screen.findByText("frontend-design", { selector: "strong" })).toBeVisible();
  fireEvent.mouseDown(screen.getByRole("tab", { name: "By stack" }), { button: 0, ctrlKey: false });
  expect(screen.getByText("Always")).toBeVisible();
});

it("describes conditions in both languages", async () => {
  const { conditionSentence } = await import("./messages");
  const c = { packages: ["Prisma", "Vue"], files: ["src/**"], request: ["feature"], signals: ["web"] };
  expect(conditionSentence(c, "en")).toBe(
    "When the project uses Prisma or Vue and the task includes files matching src/** and feature and the project has the signal web.",
  );
  expect(conditionSentence(c, "vi")).toBe(
    "Khi project dùng Prisma hoặc Vue và task có file khớp src/** và feature và project có tín hiệu web.",
  );
});

it("ignores an older project response and shows reasons safely", async () => {
  const base = createHarness().client;
  const initial = await base.skills(null);
  if (initial.kind !== "done") throw Error("fixture");
  const value = initial.value;
  let resolveOld!: (v: SkillsResult) => void;
  const old = new Promise<SkillsResult>((resolve) => {
    resolveOld = resolve;
  });
  const selected = (name: string) => ({
    ...value,
    skills: value.skills.map((s) => (s.id === "frontend-design" ? { ...s, summary: "<img src=x>" } : s)),
    project: {
      id: name,
      name,
      scannedAt: null,
      stages: value.stages.map((s) => ({
        stageId: s.id,
        skills: s.skillIds.map((id, i) => ({
          id,
          state: i === 0 ? ("on" as const) : i === 1 ? ("depends" as const) : ("off" as const),
          reason: ["replaced_by_repo", null, "deps_any", "signals_any", "unavailable"][i] ?? null,
        })),
      })),
    },
  });
  const client = {
    ...base,
    listProjects: vi.fn().mockResolvedValue([
      { projectId: "old", name: "Old" },
      { projectId: "new", name: "New" },
    ]),
    skills: vi.fn((id: string | null) =>
      id === "old"
        ? old
        : Promise.resolve({ kind: "done" as const, value: id === "new" ? selected("new") : value }),
    ),
  };
  render(
    <LocaleProvider>
      <StudioProvider client={client}>
        <Skills />
      </StudioProvider>
    </LocaleProvider>,
  );
  await screen.findByText("frontend-design", { selector: "strong" });
  const selector = await screen.findByRole("combobox", { name: "Show for project" });
  fireEvent.change(selector, { target: { value: "old" } });
  fireEvent.change(selector, { target: { value: "new" } });
  expect(await screen.findByText("<img src=x>")).toBeVisible();
  expect(document.querySelector("img")).toBeNull();
  expect(screen.getAllByText("The repository version takes precedence.")[0]).toBeVisible();
  expect(screen.getAllByText("This depends on the request, files or project scan.")[0]).toBeVisible();
  expect(screen.getAllByText("The project does not use a required package.")[0]).toBeVisible();
  expect(screen.getAllByText("The required stack signal was not found.")[0]).toBeVisible();
  expect(screen.getAllByText("The skill is unavailable.")[0]).toBeVisible();
  resolveOld({ kind: "done", value: { ...selected("old"), skills: [] } });
  await Promise.resolve();
  expect(screen.getByText("<img src=x>")).toBeVisible();
});

it("provides explanations for every project reason in both languages", async () => {
  const { messages } = await import("./messages");
  for (const locale of ["en", "vi"] as const) {
    for (const reason of [
      "deps_any",
      "signals_any",
      "replaced_by_repo",
      "missing",
      "unusedWhy",
      "dependsWhy",
      "onWhy",
    ] as const) {
      expect(messages[locale][reason].length).toBeGreaterThan(0);
    }
  }
});

it("shows unused skills without expansion", async () => {
  const client = createHarness().client;
  render(
    <LocaleProvider>
      <StudioProvider client={client}>
        <Skills />
      </StudioProvider>
    </LocaleProvider>,
  );
  expect(await screen.findByText("unused-guide")).toBeVisible();
});

it("keeps conditional skills out of Always", async () => {
  const client = createHarness().client;
  render(
    <LocaleProvider>
      <StudioProvider client={client}>
        <Skills />
      </StudioProvider>
    </LocaleProvider>,
  );
  await screen.findByText("frontend-design", { selector: "strong" });
  fireEvent.mouseDown(screen.getByRole("tab", { name: "By stack" }), { button: 0, ctrlKey: false });
  const always = screen.getByRole("heading", { name: "Always" }).closest("section")!;
  expect(always).not.toHaveTextContent("file-guide");
  expect(always).not.toHaveTextContent("request-guide");
});

it("presents real skills, readable conditions and complete stack groups", async () => {
  const client = createHarness().client;
  render(
    <LocaleProvider>
      <StudioProvider client={client}>
        <Skills />
      </StudioProvider>
    </LocaleProvider>,
  );
  expect(await screen.findByText("api-design-principles", { selector: "strong" })).toBeVisible();
  expect(screen.getByRole("option", { name: "All projects" })).toBeInTheDocument();
  expect(screen.getByRole("link", { name: /Edit.*Plan/ })).toBeVisible();
  expect(screen.getByText(/the request has an API part/)).toBeVisible();
  fireEvent.mouseDown(screen.getByRole("tab", { name: "By stack" }), { button: 0, ctrlKey: false });
  expect(screen.getByRole("heading", { name: "Depends on the request or files" })).toBeVisible();
  const result = await client.skills(null);
  if (result.kind !== "done") throw Error("fixture");
  for (const skill of result.value.skills.filter((s) => s.uses.some((u) => u.state !== "unused"))) {
    expect(screen.getAllByText(skill.id, { selector: "strong" }).length).toBeGreaterThan(0);
  }
});

it("translates request types and file signals while joining kinds with and", async () => {
  const { conditionSentence } = await import("./messages");
  const c = {
    packages: [],
    files: ["src/**"],
    request: ["api", "db", "ui", "other"],
    signals: ["components.json"],
  };
  expect(conditionSentence(c, "en")).toBe(
    "When the task includes files matching src/** and the request has an API part or the request has a database part or the request has a user interface part or other and the project has the file components.json.",
  );
  expect(conditionSentence(c, "vi")).toBe(
    "Khi task có file khớp src/** và yêu cầu có phần API hoặc yêu cầu có phần database hoặc yêu cầu có phần giao diện hoặc other và project có file components.json.",
  );
});

it("orders stage cards and presents file patterns as code", async () => {
  const client = createHarness().client;
  render(
    <LocaleProvider>
      <StudioProvider client={client}>
        <Skills />
      </StudioProvider>
    </LocaleProvider>,
  );
  await screen.findByRole("link", { name: "Edit Plan" });
  const links = screen
    .getAllByRole("link", { name: /^Edit / })
    .map((link) => link.getAttribute("aria-label"));
  expect(links).toEqual([
    "Edit Plan",
    "Edit UI design",
    "Edit UI prototype",
    "Edit Implement",
    "Edit Review",
  ]);
  expect(screen.getByText("**/*.tsx", { selector: "code" })).toBeVisible();
  expect(screen.getByText(/No skill yet:/)).toBeVisible();
  expect(screen.queryByText("Available")).not.toBeInTheDocument();
});

it("shows scopes from the fixture", async () => {
  const client = createHarness({ allProjects: true }).client;
  render(
    <LocaleProvider>
      <StudioProvider client={client}>
        <Skills />
      </StudioProvider>
    </LocaleProvider>,
  );
  expect((await screen.findAllByText(/Scope: All of YuCrew/)).length).toBeGreaterThan(0);
  expect(
    (await screen.findByText("repo-guide", { selector: "strong" })).closest("article"),
  ).toHaveTextContent("Scope: Notes, Agent Kit");
  expect(
    (await screen.findByText("package-guide", { selector: "strong" })).closest("article"),
  ).toHaveTextContent("Scope: Notes, Agent Kit");
  const result = await client.skills(null);
  if (result.kind !== "done") throw Error("fixture");
  expect(
    result.value.skills.some((s) => s.scope.place === "repository" && s.scope.projects.length === 2),
  ).toBe(true);
  expect(
    result.value.skills.some(
      (s) =>
        s.scope.place === "aegisflow" && Array.isArray(s.scope.projects) && s.scope.projects.length === 2,
    ),
  ).toBe(true);
});
it("explains when there are no stages or skills", async () => {
  const client = createHarness().client;
  const original = client.skills;
  client.skills = async (project) => {
    const result = await original(project);
    if (result.kind !== "done") return result;
    return { ...result, value: { ...result.value, stages: [], skills: [], stacks: [] } };
  };
  render(
    <LocaleProvider>
      <StudioProvider client={client}>
        <Skills />
      </StudioProvider>
    </LocaleProvider>,
  );
  expect(await screen.findByText("No skill yet")).toBeVisible();
  fireEvent.mouseDown(screen.getByRole("tab", { name: "By stack" }), { button: 0, ctrlKey: false });
  fireEvent.click(screen.getByRole("tab", { name: "By stack" }));
  expect(screen.getAllByText("No skill yet")).toHaveLength(2);
});

it("connects each view tab to its panel", async () => {
  const client = createHarness().client;
  render(
    <LocaleProvider>
      <StudioProvider client={client}>
        <Skills />
      </StudioProvider>
    </LocaleProvider>,
  );
  await screen.findByText("frontend-design", { selector: "strong" });
  for (const tab of screen.getAllByRole("tab")) {
    const panel = document.getElementById(tab.getAttribute("aria-controls") ?? "");
    expect(panel).toHaveAttribute("role", "tabpanel");
  }
});
