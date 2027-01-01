import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { createHarness } from "@/lib/fixture/test-harness";
import { LocaleProvider } from "@/lib/i18n/provider";
import { StudioProvider } from "@/lib/studio-provider";
import { Skills } from "./skills";
import { SkillTicket } from "./skill-ticket";
import type { Preview } from "@/lib/skill-add";

it("finds candidates and allows choosing one", async () => {
  const client = createHarness().client;
  render(
    <LocaleProvider>
      <StudioProvider client={client}>
        <Skills />
      </StudioProvider>
    </LocaleProvider>,
  );
  fireEvent.click(await screen.findByRole("button", { name: "Describe a need" }));
  fireEvent.change(screen.getByLabelText("What should the skill help with?"), {
    target: { value: "Vue tests" },
  });
  fireEvent.click(screen.getByRole("button", { name: "Find skills" }));
  expect(await screen.findByText("vue-testing-skill")).toBeVisible();
  const choices = screen.getAllByRole("button", { name: "Read and sort" });
  expect(choices).toHaveLength(3);
  fireEvent.click(choices[0]);
  expect(await screen.findByText("Selected")).toBeVisible();
  expect(
    await screen.findByText("This skill offers practical guidance for the selected work."),
  ).toBeVisible();
  expect(screen.getByRole("button", { name: "Select every AI stage" })).toBeVisible();
  expect(screen.getByText("Applies to")).toBeVisible();
  expect(screen.getByText("Preview")).toBeVisible();
});

it("keeps the newest preview when responses arrive out of order", async () => {
  const base = createHarness().client;
  const { searchId } = await base.createSkillSearch({ kind: "link", url: "test" }, "preview-test");
  const before = await base.skillSearch(searchId);
  await base.readSkillSearch(searchId, before.candidates[0].id, before.etag, "read");
  const search = await base.skillSearch(searchId);
  const replies: ((value: Preview) => void)[] = [];
  const client = {
    ...base,
    previewSkillSearch: vi.fn(() => new Promise<Preview>((resolve) => replies.push(resolve))),
  };
  render(
    <LocaleProvider>
      <StudioProvider client={client}>
        <SkillTicket search={search} stages={[]} projects={[]} />
      </StudioProvider>
    </LocaleProvider>,
  );
  await waitFor(() => expect(replies).toHaveLength(1));
  fireEvent.click(screen.getByLabelText("Choose projects"));
  await waitFor(() => expect(replies).toHaveLength(2));
  await act(async () =>
    replies[1]({
      perStage: [{ stage: "plan", projectId: null, now: 1, after: 2, limit: 10, leftOut: [] }],
      blocked: [],
      pullRequests: 2,
    }),
  );
  await act(async () =>
    replies[0]({
      perStage: [{ stage: "plan", projectId: null, now: 0, after: 1, limit: 10, leftOut: [] }],
      blocked: [],
      pullRequests: 1,
    }),
  );
  expect(screen.getByText("Selected stages have room, at most 2/10 skills")).toBeVisible();
});

it("hides the block when the endpoint does not exist", async () => {
  const client = {
    ...createHarness().client,
    skillSearches: async () => ({ kind: "not_supported" as const }),
  };
  render(
    <LocaleProvider>
      <StudioProvider client={client}>
        <Skills />
      </StudioProvider>
    </LocaleProvider>,
  );
  await screen.findByText("frontend-design", { selector: "strong" });
  expect(screen.queryByRole("heading", { name: "Add a skill" })).not.toBeInTheDocument();
});

it("keeps author text as text and only links GitHub sources", async () => {
  const base = createHarness().client;
  const { searchId } = await base.createSkillSearch({ kind: "need", text: "test" }, "unsafe");
  const search = await base.skillSearch(searchId);
  search.candidates[0] = {
    ...search.candidates[0],
    summary: "<img src=x>",
    source: { ...search.candidates[0].source, url: "https://example.com/" },
  };
  const client = { ...base, skillSearches: async () => ({ kind: "done" as const, items: [search] }) };
  render(
    <LocaleProvider>
      <StudioProvider client={client}>
        <Skills />
      </StudioProvider>
    </LocaleProvider>,
  );
  expect(await screen.findByText("<img src=x>")).toBeVisible();
  expect(document.querySelector("img")).toBeNull();
  expect(screen.queryByRole("link", { name: "example/vue-testing-skill" })).not.toBeInTheDocument();
});

it("requires confirmation before adding and reports the result", async () => {
  const base = createHarness().client;
  const { searchId } = await base.createSkillSearch({ kind: "link", url: "test" }, "confirm-test");
  const before = await base.skillSearch(searchId);
  await base.readSkillSearch(searchId, before.candidates[0].id, before.etag, "read");
  const search = await base.skillSearch(searchId);
  const add = vi.fn(async () => ({ result: "added" as const, skill: "example" }));
  const client = { ...base, addSkillSearch: add };
  render(
    <LocaleProvider>
      <StudioProvider client={client}>
        <SkillTicket search={search} stages={[{ id: "plan" }]} projects={[]} />
      </StudioProvider>
    </LocaleProvider>,
  );
  fireEvent.click(screen.getByRole("button", { name: "Select every AI stage" }));
  await waitFor(() => expect(screen.getByRole("button", { name: "Add skill" })).toBeEnabled());
  fireEvent.click(screen.getByRole("button", { name: "Add skill" }));
  expect(add).not.toHaveBeenCalled();
  expect(screen.getByRole("dialog")).toHaveTextContent("no evaluation yet");
  fireEvent.click(screen.getByRole("button", { name: /^Add$/ }));
  await waitFor(() => expect(add).toHaveBeenCalledOnce());
  expect(await screen.findByText(/Added\. Takes effect/)).toBeVisible();
});

it("persists an added fixture skill with its scope in the reloaded list", async () => {
  const client = createHarness().client;
  const { searchId } = await client.createSkillSearch({ kind: "link", url: "test" }, "persist-test");
  const search = await client.skillSearch(searchId);
  await client.readSkillSearch(searchId, search.candidates[0].id, search.etag, "read");
  const ready = await client.skillSearch(searchId);
  await client.addSkillSearch(
    searchId,
    { stages: ["plan"], when: [], target: { place: "aegisflow", projects: "all" }, asDraft: false },
    ready.etag,
    "add",
  );
  const page = await client.skills(null);
  expect(page.kind).toBe("done");
  if (page.kind === "done") expect(page.value.skills.some((s) => s.id === "vue-testing-skill")).toBe(true);
});

it.each([
  ["draft", "Draft created"],
  ["proposal", "Suggestion saved"],
  ["pull_requests", "Pull requests"],
] as const)("announces the %s result", async (kind, message) => {
  const base = createHarness().client;
  const { searchId } = await base.createSkillSearch({ kind: "link", url: "test" }, `result-${kind}`);
  const before = await base.skillSearch(searchId);
  await base.readSkillSearch(searchId, before.candidates[0].id, before.etag, "read");
  const search = await base.skillSearch(searchId);
  const answer =
    kind === "draft"
      ? { result: "draft" as const, draftId: "draft" }
      : kind === "proposal"
        ? { result: "proposal" as const }
        : {
            result: "pull_requests" as const,
            items: [{ projectId: "p", state: "queued" as const, code: null, url: null }],
          };
  const client = { ...base, addSkillSearch: async () => answer };
  render(
    <LocaleProvider>
      <StudioProvider client={client}>
        <SkillTicket
          search={search}
          stages={[{ id: "plan" }]}
          projects={[{ projectId: "p", name: "Project" }]}
        />
      </StudioProvider>
    </LocaleProvider>,
  );
  fireEvent.click(screen.getByRole("button", { name: "Select every AI stage" }));
  await waitFor(() => expect(screen.getByRole("button", { name: "Add skill" })).toBeEnabled());
  fireEvent.click(screen.getByRole("button", { name: "Add skill" }));
  fireEvent.click(screen.getByRole("button", { name: /^Add$/ }));
  expect(
    await screen.findByText(new RegExp(message), { selector: kind === "pull_requests" ? "strong" : "p" }),
  ).toBeVisible();
});

it("explains empty ticket findings and overlaps", async () => {
  const base = createHarness().client;
  const client = { ...base, previewSkillSearch: vi.fn(base.previewSkillSearch) };
  const { searchId } = await client.createSkillSearch({ kind: "link", url: "test" }, "empty-ticket");
  const before = await client.skillSearch(searchId);
  await client.readSkillSearch(searchId, before.candidates[0].id, before.etag, "read");
  const search = await client.skillSearch(searchId);
  render(
    <LocaleProvider>
      <StudioProvider client={client}>
        <SkillTicket search={search} stages={[]} projects={[]} />
      </StudioProvider>
    </LocaleProvider>,
  );
  expect(screen.getByText("No overlap with existing skills")).toBeVisible();
  expect(screen.getByText("No risks found")).toBeVisible();
  await waitFor(() => expect(client.previewSkillSearch).toHaveBeenCalled());
  await waitFor(() => expect(screen.queryByText("Loading preview")).not.toBeInTheDocument());
  expect(screen.queryByText(/at most 0\/6 skills/)).not.toBeInTheDocument();
});

it("reuses a search key only when the answer is lost", async () => {
  const base = createHarness().client;
  const keys: string[] = [];
  const create = vi.fn(async (...args: Parameters<typeof base.createSkillSearch>) => {
    keys.push(args[1]);
    if (keys.length === 1) throw new Error("response_lost");
    return base.createSkillSearch(...args);
  });
  render(
    <LocaleProvider>
      <StudioProvider client={{ ...base, createSkillSearch: create }}>
        <Skills />
      </StudioProvider>
    </LocaleProvider>,
  );
  const input = await screen.findByLabelText("GitHub link of a skill, plugin or MCP server");
  fireEvent.change(input, { target: { value: "test" } });
  fireEvent.click(screen.getByRole("button", { name: "Read and sort" }));
  await screen.findByRole("alert");
  fireEvent.click(screen.getByRole("button", { name: "Read and sort" }));
  await screen.findByText("vue-testing-skill");
  fireEvent.click(screen.getAllByRole("button", { name: "Read and sort" })[0]);
  await waitFor(() => expect(keys).toHaveLength(3));
  expect(keys[0]).toBe(keys[1]);
  expect(keys[2]).not.toBe(keys[1]);
});

it("reuses a read key after a lost answer and replaces it after success", async () => {
  const base = createHarness().client;
  const { searchId } = await base.createSkillSearch({ kind: "link", url: "test" }, "read-key-test");
  const keys: string[] = [];
  const client = {
    ...base,
    readSkillSearch: vi.fn(async (...args: Parameters<typeof base.readSkillSearch>) => {
      keys.push(args[3]);
      if (keys.length === 1) throw new Error("response_lost");
      return base.readSkillSearch(...args);
    }),
  };
  render(
    <LocaleProvider>
      <StudioProvider client={client}>
        <Skills />
      </StudioProvider>
    </LocaleProvider>,
  );
  await screen.findByText("vue-testing-skill");
  fireEvent.click(screen.getAllByRole("button", { name: "Read and sort" })[1]);
  await screen.findByRole("alert");
  fireEvent.click(screen.getAllByRole("button", { name: "Read and sort" })[1]);
  await screen.findByText("Selected");
  fireEvent.click(screen.getAllByRole("button", { name: "Read and sort" })[1]);
  await waitFor(() => expect(keys).toHaveLength(3));
  expect(keys[0]).toBe(keys[1]);
  expect(keys[2]).not.toBe(keys[1]);
  expect(searchId).toBeTruthy();
});

it("saves an MCP proposal when preview reports unsupported installation", async () => {
  const base = createHarness().client;
  const { searchId } = await base.createSkillSearch({ kind: "link", url: "mcp" }, "mcp-proposal");
  const before = await base.skillSearch(searchId);
  await base.readSkillSearch(searchId, before.candidates[0].id, before.etag, "read-mcp");
  const search = await base.skillSearch(searchId);
  const add = vi.fn(base.addSkillSearch);
  const client = {
    ...base,
    addSkillSearch: add,
    previewSkillSearch: async (...args: Parameters<typeof base.previewSkillSearch>) => ({
      ...(await base.previewSkillSearch(...args)),
      blocked: ["mcp_not_supported" as const],
    }),
  };
  render(
    <LocaleProvider>
      <StudioProvider client={client}>
        <SkillTicket search={search} stages={[{ id: "plan" }]} projects={[]} />
      </StudioProvider>
    </LocaleProvider>,
  );
  fireEvent.click(screen.getByRole("button", { name: "Select every AI stage" }));
  const proposal = screen.getByRole("button", { name: "Save as a suggestion" });
  await waitFor(() => expect(proposal).toBeEnabled());
  fireEvent.click(proposal);
  fireEvent.click(screen.getByRole("button", { name: /^Add$/ }));
  expect(await screen.findByText(/Suggestion saved/)).toBeVisible();
  expect(add).toHaveBeenCalledOnce();
});

it("requests optional community posts without changing the ticket", async () => {
  const client = createHarness().client;
  const { searchId } = await client.createSkillSearch({ kind: "link", url: "test" }, "community-test");
  const before = await client.skillSearch(searchId);
  await client.readSkillSearch(searchId, before.candidates[0].id, before.etag, "read-community");
  render(
    <LocaleProvider>
      <StudioProvider client={client}>
        <Skills />
      </StudioProvider>
    </LocaleProvider>,
  );
  fireEvent.click(await screen.findByRole("button", { name: "What people say" }));
  expect(await screen.findByText("No posts found")).toBeVisible();
  expect(screen.getByText("Posts of the last 30 days, not checked by YuCrew")).toBeVisible();
  expect(screen.getByText("This skill offers practical guidance for the selected work.")).toBeVisible();
});

it("renders source and date as untrusted post text", async () => {
  const base = createHarness().client;
  const { searchId } = await base.createSkillSearch({ kind: "link", url: "test" }, "community-posts");
  const first = await base.skillSearch(searchId);
  await base.readSkillSearch(searchId, first.candidates[0].id, first.etag, "read-posts");
  const search = await base.skillSearch(searchId);
  search.community = {
    state: "ready",
    code: null,
    items: [
      {
        source: "github",
        title: "<img src=x>",
        date: "2026-12-28",
        points: null,
        comments: 3,
        link: "https://github.com/a/b/issues/1",
      },
    ],
  };
  const client = { ...base, skillSearches: async () => ({ kind: "done" as const, items: [search] }) };
  render(
    <LocaleProvider>
      <StudioProvider client={client}>
        <Skills />
      </StudioProvider>
    </LocaleProvider>,
  );
  expect(await screen.findByRole("link", { name: "<img src=x>" })).toHaveAttribute(
    "href",
    "https://github.com/a/b/issues/1",
  );
  expect(screen.getByText(/GitHub · 2026-12-28 · 3 comments/)).toBeVisible();
  expect(document.querySelector("img")).toBeNull();
});

it("shows the community disclaimer in Vietnamese", async () => {
  localStorage.setItem("aegisflow.locale", "vi");
  try {
    const client = createHarness().client;
    const { searchId } = await client.createSkillSearch({ kind: "link", url: "test" }, "community-vi");
    const before = await client.skillSearch(searchId);
    await client.readSkillSearch(searchId, before.candidates[0].id, before.etag, "read-vi");
    render(
      <LocaleProvider>
        <StudioProvider client={client}>
          <Skills />
        </StudioProvider>
      </LocaleProvider>,
    );
    expect(await screen.findByRole("button", { name: "Mọi người nói gì" })).toBeVisible();
    expect(screen.getByText("Bài đăng trong 30 ngày qua, chưa được YuCrew kiểm chứng")).toBeVisible();
  } finally {
    localStorage.removeItem("aegisflow.locale");
  }
});

it("shows the community failure code", async () => {
  const base = createHarness().client;
  const { searchId } = await base.createSkillSearch({ kind: "link", url: "test" }, "community-timeout");
  const before = await base.skillSearch(searchId);
  await base.readSkillSearch(searchId, before.candidates[0].id, before.etag, "read-timeout");
  const search = await base.skillSearch(searchId);
  search.community = { state: "failed", code: "timeout", items: [] };
  const client = { ...base, skillSearches: async () => ({ kind: "done" as const, items: [search] }) };
  render(
    <LocaleProvider>
      <StudioProvider client={client}>
        <Skills />
      </StudioProvider>
    </LocaleProvider>,
  );
  expect(await screen.findByText("The post search timed out.")).toBeVisible();
});

it.each(["en", "vi"] as const)("shows a nonblocking skill ceiling warning in %s", async (locale) => {
  const base = createHarness().client;
  const { searchId } = await base.createSkillSearch({ kind: "link", url: "test" }, `warn-${locale}`);
  const before = await base.skillSearch(searchId);
  await base.readSkillSearch(searchId, before.candidates[0].id, before.etag, "read");
  const search = await base.skillSearch(searchId);
  search.ticket!.stages = ["plan"];
  const client = {
    ...base,
    previewSkillSearch: async () => ({
      perStage: [
        { stage: "plan", projectId: null, now: 10, after: 11, limit: 10 as const, leftOut: ["extra-skill"] },
      ],
      blocked: [],
      pullRequests: 0,
    }),
  };
  localStorage.setItem("aegisflow.locale", locale);
  render(
    <LocaleProvider>
      <StudioProvider client={client}>
        <SkillTicket search={search} stages={[]} projects={[]} />
      </StudioProvider>
    </LocaleProvider>,
  );
  expect(
    await screen.findByText(
      locale === "vi"
        ? /Skill bị bỏ do vượt giới hạn: extra-skill/
        : /Skills left out because the limit is exceeded: extra-skill/,
    ),
  ).toBeVisible();
  expect(screen.getByRole("button", { name: locale === "vi" ? "Thêm skill" : "Add skill" })).toBeEnabled();
  localStorage.clear();
});
