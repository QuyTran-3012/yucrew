import { render, screen } from "@testing-library/react";
import { expect, it } from "vitest";
import { createHarness } from "@/lib/fixture/test-harness";
import { LocaleProvider } from "@/lib/i18n/provider";
import { StudioProvider } from "@/lib/studio-provider";
import { LibraryStack } from "./stack";

it("opens the stack with four tabs", async () => {
  const harness = createHarness({ libraryOwner: true });
  const list = await harness.client.libraryReleases();
  if (list.kind !== "done") throw Error("fixture");
  const policy = await harness.client.libraryPolicy();
  if (policy.kind !== "done") throw Error("fixture");
  const client = {
    ...harness.client,
    libraryPolicy: async () => ({
      kind: "done" as const,
      value: {
        ...policy.value,
        policy: {
          library_digest: list.value.items[0].digest,
          stages: [],
          cases_stacks: [],
          case_passages: 3,
          case_tokens: 2000,
        },
      },
    }),
  };
  window.history.replaceState(null, "", "/library/typescript");
  render(
    <LocaleProvider>
      <StudioProvider client={client}>
        <LibraryStack stack="typescript" />
      </StudioProvider>
    </LocaleProvider>,
  );
  expect(await screen.findByRole("tab", { name: "Overview" })).toBeTruthy();
  expect(screen.getByRole("tab", { name: "Rules" })).toBeTruthy();
  expect(screen.getByRole("tab", { name: "Sample files" })).toBeTruthy();
  expect(screen.getByRole("tab", { name: "Checks and cases" })).toBeTruthy();
  for (const tab of screen.getAllByRole("tab")) {
    expect(document.getElementById(tab.getAttribute("aria-controls") ?? "")).toHaveAttribute(
      "role",
      "tabpanel",
    );
  }
});

it("shows paired examples in a responsive grid", async () => {
  const { Content } = await import("./detail");
  const { messages } = await import("./messages");
  render(<Content parts={[{ type: "examples", wrong: "Bad", right: "Good" }]} m={messages.en} />);
  const grid = screen.getByText("Bad").parentElement?.parentElement;
  expect(grid).toHaveClass("grid", "md:grid-cols-2");
  expect(grid).toContainElement(screen.getByText("Good"));
});

it("retries an unavailable policy and shows the approved fallback", async () => {
  const { fireEvent } = await import("@testing-library/react");
  const h = createHarness({ libraryOwner: true });
  let fail = true;
  const client = {
    ...h.client,
    libraryPolicy: async () =>
      fail ? { kind: "unavailable" as const, code: "read_error" as const } : h.client.libraryPolicy(),
  };
  window.history.replaceState(null, "", "/library/typescript");
  render(
    <LocaleProvider>
      <StudioProvider client={client}>
        <LibraryStack stack="typescript" />
      </StudioProvider>
    </LocaleProvider>,
  );
  expect(await screen.findByRole("alert")).toHaveTextContent("Could not load");
  fail = false;
  fireEvent.click(screen.getByRole("button", { name: "Retry" }));
  expect(await screen.findByRole("tab", { name: "Overview" })).toBeVisible();
});

it("summarizes what the stack contains and how it is used", async () => {
  const h = createHarness({ libraryOwner: true });
  const list = await h.client.libraryReleases();
  const policy = await h.client.libraryPolicy();
  if (list.kind !== "done" || policy.kind !== "done") throw Error("fixture");
  const client = {
    ...h.client,
    libraryPolicy: async () => ({
      kind: "done" as const,
      value: {
        ...policy.value,
        policy: {
          library_digest: list.value.items[0].digest,
          stages: [],
          cases_stacks: [],
          case_passages: 3,
          case_tokens: 2000,
        },
      },
    }),
  };
  window.history.replaceState(null, "", "/library/typescript");
  render(
    <LocaleProvider>
      <StudioProvider client={client}>
        <LibraryStack stack="typescript" />
      </StudioProvider>
    </LocaleProvider>,
  );
  expect(await screen.findByText("Guidance for work using this stack.")).toBeVisible();
  expect(screen.getByText(/Sample files:/)).toBeVisible();
  expect(screen.getByText(/Checks and cases:/)).toBeVisible();
});

it("shows the approved fallback on a stack page", async () => {
  const { client } = createHarness({ libraryOwner: true });
  window.history.replaceState(null, "", "/library/typescript");
  render(
    <LocaleProvider>
      <StudioProvider client={client}>
        <LibraryStack stack="typescript" />
      </StudioProvider>
    </LocaleProvider>,
  );
  expect(await screen.findByRole("tab", { name: "Overview" })).toBeVisible();
  expect(screen.getByText("Agents do not use this release yet. Turn it on in")).toBeVisible();
  expect(screen.getByRole("link", { name: "Agent Registry" })).toHaveAttribute("href", "/workspace/agents");
});

it("shows loading and a retry when the selected release read is rejected", async () => {
  const h = createHarness({ libraryOwner: true });
  let reject!: (reason: Error) => void;
  const client = {
    ...h.client,
    libraryRelease: () =>
      new Promise<Awaited<ReturnType<typeof h.client.libraryRelease>>>((_resolve, fail) => {
        reject = fail;
      }),
  };
  window.history.replaceState(null, "", "/library/typescript");
  render(
    <LocaleProvider>
      <StudioProvider client={client}>
        <LibraryStack stack="typescript" />
      </StudioProvider>
    </LocaleProvider>,
  );
  expect(screen.getByRole("status")).toHaveTextContent("Loading");
  const { act, waitFor } = await import("@testing-library/react");
  await waitFor(() => expect(reject).toBeTypeOf("function"));
  await act(async () => reject(Error("failed")));
  expect(await screen.findByRole("alert")).toHaveTextContent("Could not load");
  expect(screen.queryByRole("tab", { name: "Overview" })).toBeNull();
});

it("shows projects and folders using the stack", async () => {
  const h = createHarness({ libraryOwner: true });
  const client = {
    ...h.client,
    libraryUsage: async () => ({
      kind: "done" as const,
      value: {
        items: [
          { stackId: "typescript", projects: [{ projectId: "p1", name: "Project One", paths: ["web"] }] },
        ],
      },
    }),
  };
  window.history.replaceState(null, "", "/library/typescript");
  render(
    <LocaleProvider>
      <StudioProvider client={client}>
        <LibraryStack stack="typescript" />
      </StudioProvider>
    </LocaleProvider>,
  );
  expect(await screen.findByText("Project One")).toHaveAttribute(
    "href",
    "/workspace/repositories?project=p1",
  );
  expect(screen.getByText(/web/)).toBeVisible();
});

it.each([
  [
    "en",
    "No projects use this stack yet.",
    "Could not load stack usage.",
    "Agents do not use this release yet. Turn it on in",
  ],
  [
    "vi",
    "Chưa có dự án dùng stack này.",
    "Không tải được thông tin sử dụng stack.",
    "Agent chưa dùng bản này. Bật ở",
  ],
])("shows empty and failed usage in %s", async (locale, empty, error, notice) => {
  localStorage.setItem("aegisflow.locale", locale);
  const h = createHarness({ libraryOwner: true });
  const client = { ...h.client, libraryUsage: async () => ({ kind: "done" as const, value: { items: [] } }) };
  window.history.replaceState(null, "", "/library/typescript");
  const view = render(
    <LocaleProvider>
      <StudioProvider client={client}>
        <LibraryStack stack="typescript" />
      </StudioProvider>
    </LocaleProvider>,
  );
  expect(await screen.findByText(empty)).toBeVisible();
  expect(screen.getByText(notice)).toBeVisible();
  expect(screen.getByRole("link", { name: "Agent Registry" })).toHaveAttribute("href", "/workspace/agents");
  view.unmount();
  const broken = {
    ...h.client,
    libraryUsage: async () => {
      throw Error("offline");
    },
  };
  render(
    <LocaleProvider>
      <StudioProvider client={broken}>
        <LibraryStack stack="typescript" />
      </StudioProvider>
    </LocaleProvider>,
  );
  expect(await screen.findByText(error)).toBeVisible();
  localStorage.removeItem("aegisflow.locale");
});
