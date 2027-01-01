import { fireEvent, render, screen } from "@testing-library/react";
import { expect, it } from "vitest";
import { LocaleProvider } from "@/lib/i18n/provider";
import { StudioProvider } from "@/lib/studio-provider";
import { createHarness } from "@/lib/fixture/test-harness";
import { ContextTrace } from "./context-trace";
import { blockedText, reasonCodes } from "@/features/context/messages";

it.each(["en", "vi"] as const)("shows missing tokens and collapses rules in %s", async (locale) => {
  localStorage.setItem("aegisflow.locale", locale);
  const h = createHarness();
  const snapshot = await h.client.snapshot(h.projectId);
  const run = snapshot.stageRuns[0].data.stage_run_id;
  const trace = await h.client.context(h.projectId, run);
  const attempt = trace.attempts[0];
  expect(attempt).toBeDefined();
  h.client.context = async () => ({
    attempts: [
      {
        ...attempt,
        inputTokens: null,
        rules: Array.from({ length: 11 }, (_, i) => ({
          path: `rule-${i}.md`,
          start: 1,
          end: 2,
          reason: "required",
          required: true,
        })),
      },
    ],
  });
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <ContextTrace runId={run} number={attempt.number} />
      </StudioProvider>
    </LocaleProvider>,
  );
  fireEvent.click(await screen.findByText(locale === "vi" ? /token ước lượng/ : /estimated tokens/));
  expect(await screen.findByText(/rule-0\.md/)).toBeVisible();
  expect(screen.getByText(/rule-10\.md/)).not.toBeVisible();
  expect(
    screen.getByText(locale === "vi" ? /chưa có token thực tế/ : /no actual tokens yet/),
  ).toBeInTheDocument();
  fireEvent.click(screen.getByText(locale === "vi" ? /Xem thêm/ : /Show more/));
  expect(screen.getByText(/rule-10\.md/)).toBeVisible();
  localStorage.clear();
});
it.each(reasonCodes)("provides a plain reason for %s", (code) => {
  expect(blockedText(code, "en")).not.toContain(code);
  expect(blockedText(code, "vi")).not.toContain(code);
});
it("includes an unknown reason code", () => expect(blockedText("new_code", "en")).toContain("new_code"));
it("explains a blocked source and omitted material", async () => {
  localStorage.setItem("aegisflow.locale", "en");
  const h = createHarness();
  const snapshot = await h.client.snapshot(h.projectId);
  const run = snapshot.stageRuns[0].data.stage_run_id;
  const attempt = (await h.client.context(h.projectId, run)).attempts[0];
  h.client.context = async () => ({
    attempts: [
      { ...attempt, reason: "rule_conflict", blockedItems: ["AGENTS.md:2"], dropped: ["pack/listing"] },
    ],
  });
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <ContextTrace runId={run} number={attempt.number} />
      </StudioProvider>
    </LocaleProvider>,
  );
  expect(await screen.findByText(/Required rules conflict, fix AGENTS.md:2/)).toBeVisible();
  fireEvent.click(screen.getByText(/estimated tokens/));
  expect(screen.getByText(/pack\/listing.*fit/)).toBeVisible();
  localStorage.clear();
});
it.each(["en", "vi"] as const)("collapses compiled context in %s", async (locale) => {
  localStorage.setItem("aegisflow.locale", locale);
  const h = createHarness();
  const snapshot = await h.client.snapshot(h.projectId);
  const run = snapshot.stageRuns[0].data.stage_run_id;
  const attempt = (await h.client.context(h.projectId, run)).attempts[0];
  h.client.context = async () => ({ attempts: [{ ...attempt, reason: null, status: "compiled" }] });
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <ContextTrace runId={run} number={attempt.number} />
      </StudioProvider>
    </LocaleProvider>,
  );
  const summary = await screen.findByText(locale === "vi" ? /120 token ước lượng/ : /120 estimated tokens/);
  expect(summary.closest("details")).not.toHaveAttribute("open");
  localStorage.clear();
});
it.each(["en", "vi"] as const)("shows named parts and hides empty lists in %s", async (locale) => {
  localStorage.setItem("aegisflow.locale", locale);
  const h = createHarness();
  const run = (await h.client.snapshot(h.projectId)).stageRuns[0].data.stage_run_id;
  const attempt = (await h.client.context(h.projectId, run)).attempts[0];
  h.client.context = async () => ({
    attempts: [
      {
        ...attempt,
        rules: [],
        skills: [],
        skipped: [],
        outputs: [],
        parts: [{ name: "frame", kind: "frame", tokens: 30, required: true }],
      },
    ],
  });
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <ContextTrace runId={run} number={attempt.number} />
      </StudioProvider>
    </LocaleProvider>,
  );
  fireEvent.click(await screen.findByText(locale === "vi" ? /token ước lượng/ : /estimated tokens/));
  expect(screen.getByText(locale === "vi" ? /Khung hướng dẫn/ : /Instruction frame/)).toBeVisible();
  expect(screen.queryByText(locale === "vi" ? "Quy tắc" : "Rules")).not.toBeInTheDocument();
  localStorage.clear();
});
it.each(["en", "vi"] as const)(
  "reloads when status or revision changes, not when selecting an attempt in %s",
  async (locale) => {
    localStorage.setItem("aegisflow.locale", locale);
    const h = createHarness();
    const run = (await h.client.snapshot(h.projectId)).stageRuns[0].data.stage_run_id;
    const original = h.client.context.bind(h.client);
    let calls = 0;
    h.client.context = async (...args) => {
      calls++;
      return original(...args);
    };
    const view = (number: number, revision: number, status: string) => (
      <LocaleProvider>
        <StudioProvider client={h.client}>
          <ContextTrace runId={run} number={number} revision={revision} status={status} />
        </StudioProvider>
      </LocaleProvider>
    );
    const rendered = render(view(1, 1, "running"));
    await screen.findByText(locale === "vi" ? /token ước lượng/ : /estimated tokens/);
    expect(calls).toBe(1);
    rendered.rerender(view(2, 1, "running"));
    expect(calls).toBe(1);
    rendered.rerender(view(1, 2, "succeeded"));
    await screen.findByText(locale === "vi" ? /token ước lượng/ : /estimated tokens/);
    expect(calls).toBe(2);
    localStorage.clear();
  },
);

it.each(["en", "vi"] as const)("lists used and left out knowledge passages in %s", async (locale) => {
  localStorage.setItem("aegisflow.locale", locale);
  const h = createHarness();
  const run = (await h.client.snapshot(h.projectId)).stageRuns[0].data.stage_run_id;
  const attempt = (await h.client.context(h.projectId, run)).attempts[0];
  const passage = { version: 2, digest: "a".repeat(64), shared: false, skipped: null };
  h.client.context = async () => ({
    attempts: [
      {
        ...attempt,
        knowledge: [
          { ...passage, sourceId: "ks-used" },
          { ...passage, sourceId: "ks-out", shared: true, skipped: "window" },
          { ...passage, sourceId: "ks-odd", skipped: "new_reason" },
        ],
      },
    ],
  });
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <ContextTrace runId={run} number={attempt.number} />
      </StudioProvider>
    </LocaleProvider>,
  );
  fireEvent.click(await screen.findByText(locale === "vi" ? /token ước lượng/ : /estimated tokens/));
  const [used, out, odd] = screen.getAllByRole("link").map((link) => link.closest("li")!);
  expect(used).toHaveTextContent(locale === "vi" ? "Đã dùng" : "Used");
  expect(used).toHaveTextContent("a".repeat(12));
  expect(out).toHaveTextContent(locale === "vi" ? "không vừa cửa sổ" : "does not fit the context window");
  expect(odd).toHaveTextContent("new_reason");
  expect(used.querySelector("a")).toHaveAttribute(
    "href",
    expect.stringContaining("source=ks-used&scope=project"),
  );
  expect(out.querySelector("a")).toHaveAttribute("href", expect.stringContaining("scope=shared"));
  localStorage.clear();
});

it.each(["en", "vi"] as const)(
  "shows library entries and omissions without private content in %s",
  async (locale) => {
    localStorage.setItem("aegisflow.locale", locale);
    const h = createHarness();
    const run = (await h.client.snapshot(h.projectId)).stageRuns[0].data.stage_run_id;
    const attempt = (await h.client.context(h.projectId, run)).attempts[0];
    const entry = {
      id: "example-rule",
      kind: "rule" as const,
      digest: "x",
      releaseDigest: "release",
      version: "r1",
      scopes: [{ path: "apps/web", stack_id: "react", versions: {} }],
      tokens: 12,
      revokedRights: true,
      outdated: true,
    };
    h.client.context = async () => ({
      attempts: [
        {
          ...attempt,
          library: [entry, { ...entry, id: "example-check", tokens: 8 }],
          libraryOmitted: [{ id: "omitted-item", reason: "future_reason" }],
        },
      ],
    });
    render(
      <LocaleProvider>
        <StudioProvider client={h.client}>
          <ContextTrace runId={run} number={attempt.number} />
        </StudioProvider>
      </LocaleProvider>,
    );
    fireEvent.click(await screen.findByText(locale === "vi" ? /token ước lượng/ : /estimated tokens/));
    expect(await screen.findByText(/example-rule/)).toBeVisible();
    expect(screen.getByText(/example-check/)).toBeVisible();
    expect(screen.getByText(locale === "vi" ? "Tổng token: 20" : "Total tokens: 20")).toBeVisible();
    expect(screen.getByText(/omitted-item/)).toHaveTextContent(locale === "vi" ? "Chưa rõ" : "Unknown");
    expect(screen.getAllByText(locale === "vi" ? /Đã thu hồi sau/ : /Withdrawn since/)).toHaveLength(2);
    expect(screen.getAllByText(locale === "vi" ? /Đã cũ khi cấp/ : /Outdated when given/)).toHaveLength(2);
    localStorage.clear();
  },
);

it("shows no data for a legacy library trace", async () => {
  localStorage.setItem("aegisflow.locale", "en");
  const h = createHarness();
  const run = (await h.client.snapshot(h.projectId)).stageRuns[0].data.stage_run_id;
  const attempt = (await h.client.context(h.projectId, run)).attempts[0];
  h.client.context = async () => ({ attempts: [{ ...attempt, library: [], libraryOmitted: [] }] });
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <ContextTrace runId={run} number={attempt.number} />
      </StudioProvider>
    </LocaleProvider>,
  );
  fireEvent.click(await screen.findByText(/estimated tokens/));
  expect(screen.getAllByText("No data").length).toBeGreaterThanOrEqual(1);
  localStorage.clear();
});

it("updates the library link when ownership changes", async () => {
  localStorage.setItem("aegisflow.locale", "en");
  const h = createHarness();
  const run = (await h.client.snapshot(h.projectId)).stageRuns[0].data.stage_run_id;
  const attempt = (await h.client.context(h.projectId, run)).attempts[0];
  const entry = {
    id: "private-item",
    kind: "rule" as const,
    digest: "x",
    releaseDigest: "release",
    version: "r1",
    scopes: [{ path: ".", stack_id: "react", versions: {} }],
    tokens: 1,
    revokedRights: false,
    outdated: false,
  };
  h.client.context = async () => ({ attempts: [{ ...attempt, library: [entry], libraryOmitted: [] }] });
  let owner = true;
  h.client.viewerKind = async () => (owner ? "owner" : "manager");
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <ContextTrace runId={run} number={attempt.number} />
      </StudioProvider>
    </LocaleProvider>,
  );
  fireEvent.click(await screen.findByText(/estimated tokens/));
  expect(await screen.findByRole("link", { name: "private-item" })).toHaveAttribute(
    "href",
    "/library?release=release&item=private-item",
  );
  owner = false;
  fireEvent.focus(window);
  expect(screen.queryByRole("link", { name: "private-item" })).not.toBeInTheDocument();
  expect(screen.getByText(/private-item/)).toBeVisible();
  localStorage.clear();
});

it.each(["en", "vi"] as const)("shows both source columns with honest empty states in %s", async (locale) => {
  localStorage.setItem("aegisflow.locale", locale);
  const h = createHarness();
  const run = (await h.client.snapshot(h.projectId)).stageRuns[0].data.stage_run_id;
  const attempt = (await h.client.context(h.projectId, run)).attempts[0];
  h.client.context = async () => ({
    attempts: [{ ...attempt, knowledge: [], library: [], libraryOmitted: [] }],
  });
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <ContextTrace runId={run} number={attempt.number} />
      </StudioProvider>
    </LocaleProvider>,
  );
  expect(
    await screen.findByRole("heading", {
      name: locale === "vi" ? "Đã dùng từ Library" : "Used from Library",
    }),
  ).toBeVisible();
  expect(
    screen.getByRole("heading", { name: locale === "vi" ? "Đã dùng từ Kiến thức" : "Used from Knowledge" }),
  ).toBeVisible();
  expect(screen.getAllByText(locale === "vi" ? "Chưa có số liệu" : "No data")).toHaveLength(2);
  localStorage.clear();
});

it("limits source lookup to three pages and uses a container breakpoint", async () => {
  const h = createHarness();
  const run = (await h.client.snapshot(h.projectId)).stageRuns[0].data.stage_run_id;
  const attempt = (await h.client.context(h.projectId, run)).attempts[0];
  h.client.context = async () => ({
    attempts: [
      {
        ...attempt,
        knowledge: [
          { version: 1, digest: "a".repeat(64), shared: false, skipped: null, sourceId: "missing" },
          { version: 1, digest: "b".repeat(64), shared: true, skipped: null, sourceId: "missing-shared" },
        ],
      },
    ],
  });
  let calls = 0;
  h.client.knowledgeSources = async () => {
    calls++;
    return { items: [], nextCursor: calls < 5 ? "next" : null, retrieval: "on" };
  };
  const view = render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <ContextTrace runId={run} number={attempt.number} />
      </StudioProvider>
    </LocaleProvider>,
  );
  await screen.findByRole("link", { name: "Document missing" });
  await screen.findByRole("link", { name: "Document missing-" });
  await new Promise((resolve) => setTimeout(resolve, 10));
  expect(calls).toBeLessThanOrEqual(3);
  expect(view.container.querySelector(".\\@container")).toBeInTheDocument();
});

it.each(["en", "vi"] as const)("shows skills omitted for the limit in the attempt in %s", async (locale) => {
  localStorage.setItem("aegisflow.locale", locale);
  const h = createHarness();
  const run = (await h.client.snapshot(h.projectId)).stageRuns[0].data.stage_run_id;
  const attempt = (await h.client.context(h.projectId, run)).attempts[0];
  h.client.context = async () => ({
    attempts: [{ ...attempt, skipped: [{ id: "shop-extra", kind: "skill", reason: "over_limit" }] }],
  });
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <ContextTrace runId={run} number={attempt.number} />
      </StudioProvider>
    </LocaleProvider>,
  );
  fireEvent.click(await screen.findByText(locale === "vi" ? /token ước lượng/ : /estimated tokens/));
  expect(
    screen.getByRole("heading", { name: locale === "vi" ? "Skill bị bỏ" : "Skills left out" }),
  ).toBeVisible();
  expect(screen.getAllByText(/shop-extra/).length).toBeGreaterThan(0);
  localStorage.clear();
});
