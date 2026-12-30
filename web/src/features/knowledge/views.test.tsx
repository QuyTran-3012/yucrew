import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { beforeEach, describe, expect, it } from "vitest";
import { createHarness } from "@/lib/fixture/test-harness";
import { LocaleProvider } from "@/lib/i18n/provider";
import type { StreamEvent } from "@/generated/contracts";
import type { StudioClient } from "@/lib/studio-client";
import { StudioProvider } from "@/lib/studio-provider";
import { codeSentence, codes, eventNames, eventSentence } from "./codes";
import { at, open, press } from "./test-support";
import { KnowledgeWaiting } from "./waiting-card";

beforeEach(() => localStorage.clear());
const never = () => new Promise<never>(() => undefined);
const fail = async () => {
  throw new Error("response_lost");
};
const nothing = async () => ({ items: [], nextCursor: null, retrieval: "off" as const });

describe("tabs", () => {
  const tabs = [
    ["waiting", "knowledgeSources", "Nothing is waiting for you."],
    ["project", "knowledgeSources", "Nothing here yet."],
    ["shared", "knowledgeSources", "Nothing here yet."],
    ["proposals", "knowledgeProposals", "No proposals yet."],
  ] as const;

  it.each(tabs)("%s shows loading", async (tab, method) => {
    open(`?tab=${tab}`, () => ({ [method]: never }) as Partial<StudioClient>);
    expect((await screen.findAllByText("Loading…")).length).toBeGreaterThan(0);
  });

  it.each(tabs)("%s shows an error with a retry", async (tab, method) => {
    open(`?tab=${tab}`, () => ({ [method]: fail }) as Partial<StudioClient>);
    expect((await screen.findAllByRole("alert"))[0]).toHaveTextContent("Could not load this.");
    expect(screen.getAllByRole("button", { name: "Try again" }).length).toBeGreaterThan(0);
  });

  it.each(tabs)("%s shows its empty state", async (tab, method, text) => {
    const empty = method === "knowledgeSources" ? nothing : async () => ({ items: [], nextCursor: null });
    open(`?tab=${tab}`, () => ({ [method]: empty }) as Partial<StudioClient>);
    expect((await screen.findAllByText(text)).length).toBeGreaterThan(0);
  });

  it("opens on what waits, counts project and shared, and keeps the tab in the address", async () => {
    open();
    expect(await screen.findByRole("tab", { name: "Waiting for you (3)" })).toHaveAttribute(
      "aria-selected",
      "true",
    );
    const project = await screen.findByRole("table", { name: "This project" });
    expect(within(project).getAllByRole("row")).toHaveLength(3);
    expect(screen.getByRole("table", { name: "Shared" })).toHaveTextContent("Check the revision");
    fireEvent.mouseDown(screen.getByRole("tab", { name: "Proposals" }), { button: 0 });
    fireEvent.click(screen.getByRole("tab", { name: "Proposals" }));
    fireEvent.keyDown(screen.getByRole("tab", { name: "Proposals" }), { key: "Enter" });
    await waitFor(() => expect(window.location.search).toBe("?tab=proposals"));
    expect(await screen.findByText(/YuCrew never applies these changes/)).toBeInTheDocument();
    expect(screen.getByText("+ Keep unsent fields when handling PATCH.")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Copy" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /apply/i })).toBeNull();
  });

  it("filters by status, kind and stack", async () => {
    open("?tab=project");
    const table = await screen.findByRole("table", { name: "This project" });
    const headers = Array.from(table.querySelectorAll("thead th"))
      .slice(1)
      .map((h) => h.textContent);
    for (const row of table.querySelectorAll("tbody tr"))
      expect(
        Array.from(row.querySelectorAll("td[data-label]"), (cell) => cell.getAttribute("data-label")),
      ).toEqual(headers);
    fireEvent.change(screen.getByLabelText("Status"), { target: { value: "revoked" } });
    await waitFor(() =>
      expect(screen.getByRole("table", { name: "This project" })).not.toHaveTextContent("PATCH must keep"),
    );
    expect(screen.getByRole("table", { name: "This project" })).toHaveTextContent("Old build command");
    fireEvent.change(screen.getByLabelText("Stack"), { target: { value: "rust" } });
    await press("Apply");
    expect(await screen.findByText("Nothing here yet.")).toBeInTheDocument();
    expect(window.location.search).toContain("stack=rust");
  });

  it("loads the next page", async () => {
    open("?tab=project", (client) => ({
      knowledgeSources: (scope, query) => client.knowledgeSources(scope, { ...query, limit: 2 }),
    }));
    await screen.findByRole("table", { name: "This project" });
    expect(screen.queryByText("Old build command")).toBeNull();
    await press("Load more");
    expect(await screen.findByText("Old build command")).toBeInTheDocument();
  });

  it("lists what happened from the project events", async () => {
    open("?tab=project", (client) => ({
      snapshot: async (id) => ({
        ...(await client.snapshot(id)),
        events: [
          // Chỉ các trường màn hình đọc.
          {
            project_id: id,
            stream_seq: 1,
            schema_version: 1,
            type: "knowledge.lessons_proposed",
            payload: { proposed: 2, repeated: 0, held: 1, revoked: 0, omitted: 0, repositoryRead: false },
          } as unknown as StreamEvent,
        ],
      }),
    }));
    expect(await screen.findByText(/2 proposed, 0 repeated, 1 held/)).toHaveTextContent(
      "The repository could not be read.",
    );
  });
});

describe("details", () => {
  it("says what is served, the origins and the decisions; another project stays hidden", async () => {
    open("?source=ks-patch&scope=project");
    expect(await screen.findByText(/Nothing is served\./)).toBeInTheDocument();
    expect(screen.getByText(/request REQ-073, merge 4f2a9c1d4f2a/)).toBeInTheDocument();
    expect(screen.getByText("Version 1: from another project")).toBeInTheDocument();
    expect(screen.getByText(/Version 1: approved by Owner/)).toBeInTheDocument();
  });

  it("shows HTML, Markdown and control characters as text and hides internal tags", async () => {
    const view = open(at("ks-patch", "kv-patch-1"));
    const body = await screen.findByRole("region", { name: "Text" });
    expect(body).toHaveTextContent('<img src=x onerror="alert(1)"> and **bold** stay text.');
    expect(body).toHaveTextContent("Bell ⟨U+0007⟩ and direction ⟨U+202E⟩ marks");
    expect(view.container.querySelector("img, strong")).toBeNull();
    expect(screen.getByText("Tags: api")).toBeInTheDocument();
    expect(view.container).not.toHaveTextContent("aegis:");
    expect(screen.getByText(/suggested sharing this lesson/)).toBeInTheDocument();
    expect(screen.getByText("Not measured.")).toBeInTheDocument();
  });

  it("names the rule and file that hold a version", async () => {
    open(at("ks-conflict", "kv-conflict-1"));
    expect(
      await screen.findByText("Held: it contradicts the rule “tests.skip” in AGENTS.md (line 12)."),
    ).toBeInTheDocument();
  });

  it("compares with the previous and served version once when they are the same", async () => {
    open(at("ks-guide", "kv-guide-2"));
    expect(
      await screen.findByRole("region", { name: "Changes from the previous version" }),
    ).toHaveTextContent("Use one process per database.");
    expect(screen.queryByRole("region", { name: "Changes from the served version" })).toBeNull();
    expect(screen.getByText("Measured: passed.")).toBeInTheDocument();
  });

  it.each(["off", "on"] as const)("says once that retrieval is %s", async (retrieval) => {
    open("?tab=project", (client) => ({
      knowledgeSources: async (scope, query) => ({
        ...(await client.knowledgeSources(scope, query)),
        retrieval,
      }),
    }));
    await screen.findByRole("tab", { name: "Waiting for you (3)" });
    expect(screen.queryAllByText(/retrieval is switched off/)).toHaveLength(retrieval === "off" ? 1 : 0);
  });

  it("gives a manager no command", async () => {
    open(at("ks-patch", "kv-patch-1"), () => ({ viewerKind: async () => "manager" }));
    await screen.findByRole("region", { name: "Text" });
    expect(screen.queryByRole("button", { name: /Publish|Share|Revoke|Edit|Approve|Submit/ })).toBeNull();
  });

  it("speaks Vietnamese", async () => {
    open(at("ks-conflict", "kv-conflict-1"), undefined, "vi");
    expect(await screen.findByText(/mâu thuẫn với quy tắc “tests.skip” trong AGENTS.md/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Duyệt" })).toBeInTheDocument();
    expect(screen.getByText(/truy hồi đang tắt/)).toBeInTheDocument();
  });
});

describe("sentences", () => {
  const catalog = readFileSync(resolve("../backend/aegisflow/knowledge/catalog.py"), "utf8");
  const list = /type Code = Literal\[([^\]]+)\]/.exec(catalog)![1];
  const known = [...list.matchAll(/"(\w+)"/g)].map((match) => match[1]);

  it("has both languages for every code of the catalogue and of the routes", () => {
    expect(known.length).toBeGreaterThan(10);
    for (const code of [
      ...known,
      "owner_required",
      "idempotency_conflict",
      "invalid_idempotency_key",
      "invalid_request",
    ]) {
      expect(codes[code]?.[0], code).toBeTruthy();
      expect(codes[code]?.[1], code).toBeTruthy();
    }
    expect(codeSentence("en", "brand_new")).toBe("Refused for another reason (brand_new).");
    expect(codeSentence("vi", "brand_new")).toContain("(brand_new)");
  });

  it("has both languages for every knowledge event", () => {
    const verbs = ["draft", "submit", "approve", "publish", "share", "revoke_version", "revoke_source"];
    for (const type of [...verbs, "lessons_proposed"].map((verb) => `knowledge.${verb}`)) {
      expect(eventNames[type], type).toHaveLength(2);
      expect(eventSentence("vi", type, {})).not.toContain(type);
    }
    expect(eventSentence("en", "knowledge.new", {})).toBe("Another event (knowledge.new).");
  });
});

describe("overview item", () => {
  const card = (waiting: { pending: number; approved: number } | null) =>
    render(
      <LocaleProvider>
        <StudioProvider client={createHarness().client}>
          <KnowledgeWaiting waiting={waiting} />
        </StudioProvider>
      </LocaleProvider>,
    );

  it("counts what waits and links to the page, and stays away when nothing does", () => {
    const view = card({ pending: 2, approved: 1 });
    expect(view.container).toHaveTextContent("2 to approve, 1 to publish.");
    expect(screen.getByRole("link", { name: "Open Knowledge" })).toHaveAttribute("href", "/knowledge");
    view.unmount();
    expect(card({ pending: 0, approved: 0 }).container).toBeEmptyDOMElement();
  });
});

it.each([
  ["en", "Knowledge & rules"],
  ["vi", "Kiến thức & quy tắc"],
] as const)("uses the menu title on the knowledge page in %s", async (locale, title) => {
  open("", () => ({}), locale);
  expect(await screen.findByRole("heading", { level: 1, name: title })).toBeVisible();
});
