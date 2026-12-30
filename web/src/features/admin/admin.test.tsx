import { render, screen, fireEvent, waitFor, within } from "@testing-library/react";
import { expect, it } from "vitest";
import { StudioProvider, useStudio } from "@/lib/studio-provider";
import { LocaleProvider } from "@/lib/i18n/provider";
import { createHarness } from "@/lib/fixture/test-harness";
import { Audit } from "./audit";
import { Guardrails } from "./guardrails";

it("paginates audit without repeats and keeps filters in the URL", async () => {
  window.history.pushState(null, "", "/admin/audit");
  const h = createHarness();
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <Audit />
      </StudioProvider>
    </LocaleProvider>,
  );
  expect(await screen.findByRole("table", { name: "Audit" })).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "Load more" }));
  const table = screen.getByRole("table", { name: "Audit" });
  const headers = within(table)
    .getAllByRole("columnheader")
    .slice(1)
    .map((h) => h.textContent);
  for (const row of within(table).getAllByRole("row").slice(1))
    expect(
      Array.from(row.querySelectorAll("td[data-label]"), (cell) => cell.getAttribute("data-label")),
    ).toEqual(headers);
  const decision = (await within(table).findByText("Manager decision")).closest("tr");
  expect(decision).toHaveTextContent("after.extra_attempts: 1");
  expect(decision).toHaveTextContent("Extra attempts");
  expect(decision).not.toHaveTextContent("[object");
  expect(within(table).getAllByText("Administration")).toHaveLength(1);
  fireEvent.change(screen.getByLabelText("Source"), { target: { value: "approval" } });
  expect(window.location.search).toContain("source=approval");
});

it("shows guardrail limits and missing rule counts", async () => {
  const h = createHarness();
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <Guardrails />
      </StudioProvider>
    </LocaleProvider>,
  );
  const table = await screen.findByRole("table", { name: "Sandbox slots" });
  expect(within(table).getAllByRole("columnheader")).toHaveLength(2);
  const headers = within(table)
    .getAllByRole("columnheader")
    .slice(1)
    .map((h) => h.textContent);
  for (const row of within(table).getAllByRole("row").slice(1))
    expect(
      Array.from(row.querySelectorAll("td[data-label]"), (cell) => cell.getAttribute("data-label")),
    ).toEqual(headers);
  expect(screen.getByText("Missing rule")).toBeInTheDocument();
});

it("ignores an older filter response and restores filters from history", async () => {
  window.history.pushState(null, "", "/admin/audit");
  const h = createHarness();
  const original = h.client.audit;
  let resolveOld: ((value: Awaited<ReturnType<typeof original>>) => void) | undefined;
  h.client.audit = (_project, query) =>
    query.source
      ? original(h.projectId, query)
      : new Promise((resolve) => {
          resolveOld = resolve;
        });
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <Audit />
      </StudioProvider>
    </LocaleProvider>,
  );
  await screen.findByLabelText("Source");
  await new Promise((resolve) => setTimeout(resolve, 10));
  fireEvent.change(screen.getByLabelText("Source"), { target: { value: "approval" } });
  expect(await screen.findByText("recorded")).toBeInTheDocument();
  resolveOld?.({
    items: [
      {
        id: "old",
        source: "old",
        action: "old",
        at: "2026-01-01T00:00:00Z",
        actor: { kind: "system", id: null },
        requestId: null,
        requestKey: null,
        target: null,
        detail: {},
        detailOmitted: false,
      },
    ],
    nextCursor: null,
  });
  await new Promise((resolve) => setTimeout(resolve, 10));
  expect(screen.queryByText("old")).not.toBeInTheDocument();
  window.history.pushState(null, "", "/admin/audit?source=event&requestId=abc");
  fireEvent.popState(window);
  expect(screen.getByLabelText("Source")).toHaveValue("event");
  expect(screen.getByLabelText("Request")).toHaveValue("abc");
});

it("reports owner-only access on a global 404", async () => {
  window.history.pushState(null, "", "/admin/audit?scope=all&requestId=abc");
  const h = createHarness();
  const asked: unknown[] = [];
  h.client.audit = async (project, query) => {
    asked.push([project, query.requestId]);
    throw new (await import("@/lib/api/errors")).ApiClientError("all_projects_unavailable");
  };
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <Audit />
      </StudioProvider>
    </LocaleProvider>,
  );
  expect(await screen.findByText("Only the owner can see the whole installation.")).toBeInTheDocument();
  expect(asked.at(-1)).toEqual([null, undefined]);
  expect(screen.queryByLabelText("Request")).not.toBeInTheDocument();
});

it("renders null separately from zero and retries guardrails errors", async () => {
  const h = createHarness();
  const data = await h.client.guardrails(h.projectId);
  let calls = 0;
  h.client.guardrails = async () => {
    if (++calls === 1) throw new Error();
    return { ...data, sandboxSlots: null as unknown as number, extraRefused: 0 };
  };
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <Guardrails />
      </StudioProvider>
    </LocaleProvider>,
  );
  fireEvent.click(await screen.findByRole("button", { name: "Try again" }));
  expect(await screen.findByText("Not recorded")).toBeInTheDocument();
  expect(screen.getByText("Extra attempts refused").parentElement).toHaveTextContent("0");
});

it("shows loading and then an empty audit", async () => {
  window.history.pushState(null, "", "/admin/audit");
  const h = createHarness();
  let finish: ((page: { items: []; nextCursor: null }) => void) | undefined;
  h.client.audit = () =>
    new Promise((resolve) => {
      finish = resolve;
    });
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <Audit />
      </StudioProvider>
    </LocaleProvider>,
  );
  expect(await screen.findByRole("status")).toHaveTextContent("Loading");
  await waitFor(() => expect(finish).toBeDefined());
  finish?.({ items: [], nextCursor: null });
  expect(await screen.findByText("No data")).toBeInTheDocument();
});

it("shows API text literally and does not interpret markup", async () => {
  window.history.pushState(null, "", "/admin/audit");
  const h = createHarness();
  const payload = "<img src=x onerror=alert(1)>";
  h.client.audit = async () => ({
    items: [
      {
        id: "1",
        source: "future",
        action: payload,
        at: "2026-01-01T00:00:00Z",
        actor: { kind: "system", id: null },
        requestId: null,
        requestKey: null,
        target: null,
        detail: {},
        detailOmitted: false,
      },
    ],
    nextCursor: null,
  });
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <Audit />
      </StudioProvider>
    </LocaleProvider>,
  );
  expect(await screen.findByText(payload)).toBeInTheDocument();
  expect(document.querySelector("img[src=x]")).toBeNull();
});

function ProjectSwitch({ target }: { target: string }) {
  const { setProject } = useStudio();
  return <button onClick={() => setProject(target)}>Switch project</button>;
}

it("clears old audit rows when the project changes", async () => {
  window.history.pushState(null, "", "/admin/audit");
  const h = createHarness({ allProjects: true });
  const original = h.client.audit;
  h.client.audit = (project, query) =>
    project === h.foreignProjectId ? new Promise(() => {}) : original(project, query);
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <ProjectSwitch target={h.foreignProjectId} />
        <Audit />
      </StudioProvider>
    </LocaleProvider>,
  );
  expect(await screen.findByRole("table", { name: "Audit" })).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "Switch project" }));
  expect(screen.queryByRole("table", { name: "Audit" })).not.toBeInTheDocument();
});
