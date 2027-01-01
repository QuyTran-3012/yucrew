import { fireEvent, render, screen } from "@testing-library/react";
import { beforeEach, expect, it, vi } from "vitest";
import { LocaleProvider } from "@/lib/i18n/provider";
import { AppShell } from "./app-shell";
vi.mock("next/navigation", () => ({ usePathname: () => "/overview" }));
beforeEach(() => {
  localStorage.clear();
  document.documentElement.lang = "en";
});
function shell(projects: { id: string; name: string }[] = []) {
  return (
    <LocaleProvider>
      <AppShell
        projects={projects}
        currentProject={projects[0]?.id ?? null}
        pendingApprovals={3}
        simulated
        onProjectChange={() => {}}
      >
        <h1>Content</h1>
      </AppShell>
    </LocaleProvider>
  );
}
it("exposes navigation, pending count, active page and disabled items", () => {
  render(shell());
  expect(screen.getByRole("link", { name: "YuCrew · Dashboard" })).toHaveAttribute("href", "/overview");
  expect(screen.getByRole("link", { name: "Overview" })).toHaveAttribute("aria-current", "page");
  expect(screen.getByRole("link", { name: /Approvals.*3/ })).toHaveAttribute("href", "/approvals");
  expect(screen.getByRole("link", { name: "Requests & plans" })).toHaveAttribute("href", "/requests");
  expect(screen.getByRole("link", { name: "Runs & traces" })).toHaveAttribute("href", "/runs");
  expect(screen.getByRole("link", { name: "Repositories" })).toHaveAttribute(
    "href",
    "/workspace/repositories",
  );
  expect(screen.getByRole("link", { name: "Manager" })).toHaveAttribute("href", "/manager");
  expect(screen.getByRole("link", { name: "Settings" })).toHaveAttribute("href", "/admin/settings");
  expect(screen.getByRole("link", { name: /^Agent fleet$/ })).toHaveAttribute("href", "/fleet");
  expect(screen.getByRole("link", { name: "Knowledge & rules" })).toHaveAttribute("href", "/knowledge");
  expect(screen.queryByText("Releases")).not.toBeInTheDocument();
});
it("handles projects and persists language", () => {
  const view = render(shell());
  expect(screen.getAllByRole("combobox")).toHaveLength(1);
  expect(screen.getByLabelText("Project")).toBeDisabled();
  expect(screen.getByText("No projects yet")).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "VI · Switch to Vietnamese" }));
  expect(screen.getByText("Chưa có dự án nào")).toBeInTheDocument();
  expect(document.documentElement.lang).toBe("vi");
  view.unmount();
  render(shell([{ id: "p", name: "Example" }]));
  expect(screen.getByLabelText("Dự án")).toHaveValue("p");
  expect(screen.queryByText("Chưa có dự án nào")).not.toBeInTheDocument();
});
it("translates the overview heading", async () => {
  const { default: Overview } = await import("@/app/(console)/overview/page");
  const { StudioProvider } = await import("@/lib/studio-provider");
  const { createFixtureClient } = await import("@/lib/fixture/fixture-client");
  const values = new Map<string, string>();
  const client = createFixtureClient({
    storage: {
      getItem: (key) => values.get(key) ?? null,
      setItem: (key, value) => {
        values.set(key, value);
      },
    },
    locks: { request: async (_name, callback) => callback() },
    clock: () => new Date().toISOString(),
    id: () => crypto.randomUUID(),
    online: () => true,
    onStorage: () => () => {},
  });
  render(
    <LocaleProvider>
      <StudioProvider client={client}>
        <Overview />
      </StudioProvider>
      <AppShell
        projects={[]}
        currentProject={null}
        pendingApprovals={0}
        simulated={false}
        onProjectChange={() => {}}
      >
        {null}
      </AppShell>
    </LocaleProvider>,
  );
  fireEvent.click(screen.getByRole("button", { name: "VI · Switch to Vietnamese" }));
  expect(screen.getByRole("heading", { name: "Tổng quan" })).toBeInTheDocument();
});
it("reports a logout failure and keeps the console visible", async () => {
  vi.stubGlobal("fetch", vi.fn().mockRejectedValue(new Error("offline")));
  render(
    <LocaleProvider>
      <AppShell
        projects={[]}
        currentProject={null}
        pendingApprovals={0}
        simulated={false}
        source="api"
        onProjectChange={() => {}}
      >
        <h1>Content</h1>
      </AppShell>
    </LocaleProvider>,
  );
  fireEvent.click(screen.getByRole("button", { name: "Sign out" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("Sign out failed");
  expect(screen.getByRole("heading", { name: "Content" })).toBeVisible();
  vi.unstubAllGlobals();
});
it("shows sign out only in api mode and returns to login", async () => {
  const navigate = vi
    .spyOn(await import("@/features/session/navigate"), "navigate")
    .mockImplementation(() => {});
  const view = render(shell());
  expect(screen.queryByRole("button", { name: "Sign out" })).not.toBeInTheDocument();
  view.unmount();
  vi.stubGlobal(
    "fetch",
    vi
      .fn()
      .mockResolvedValueOnce(Response.json({ csrfToken: "test" }))
      .mockResolvedValueOnce(new Response(null, { status: 204 })),
  );
  render(
    <LocaleProvider>
      <AppShell
        projects={[]}
        currentProject={null}
        pendingApprovals={0}
        simulated={false}
        source="api"
        onProjectChange={() => {}}
      >
        {null}
      </AppShell>
    </LocaleProvider>,
  );
  fireEvent.click(screen.getByRole("button", { name: "Sign out" }));
  await vi.waitFor(() => expect(navigate).toHaveBeenCalledWith("/login"));
  vi.unstubAllGlobals();
  navigate.mockRestore();
});

it("makes the page, navigation and skip link inert only below 1400px", async () => {
  const provider = await import("@/features/ask-manager/ask-provider");
  const spy = vi
    .spyOn(provider, "useOptionalAsk")
    .mockReturnValue({ isOpen: true, openAsk: () => {}, close: () => {} });
  let wide = false;
  const listeners = new Set<() => void>();
  const media = {
    get matches() {
      return wide;
    },
    addEventListener: (_: string, cb: () => void) => listeners.add(cb),
    removeEventListener: (_: string, cb: () => void) => listeners.delete(cb),
  };
  vi.stubGlobal("matchMedia", () => media);
  const { act } = await import("@testing-library/react");
  render(shell());
  const main = screen.getByRole("main", { hidden: true });
  const sidebar = document.querySelector("aside > div")!;
  const skip = document.querySelector('a[href="#main-content"]')!;
  expect(main).toHaveAttribute("inert");
  expect(sidebar).toHaveAttribute("inert");
  expect(skip).toHaveAttribute("inert");
  act(() => {
    wide = true;
    listeners.forEach((cb) => cb());
  });
  expect(main).not.toHaveAttribute("inert");
  expect(sidebar).not.toHaveAttribute("inert");
  expect(skip).not.toHaveAttribute("inert");
  spy.mockRestore();
  vi.unstubAllGlobals();
});

it("names the rail button and closes an expanded panel", async () => {
  const provider = await import("@/features/ask-manager/ask-provider");
  const close = vi.fn();
  const openAsk = vi.fn();
  const spy = vi.spyOn(provider, "useOptionalAsk").mockReturnValue({ isOpen: false, openAsk, close });
  const view = render(shell());
  const button = screen.getByRole("button", { name: "Ask Manager" });
  expect(button).toHaveAttribute("aria-expanded", "false");
  expect(button.querySelector("svg")).toBeInTheDocument();
  expect(button.querySelector("span")).toHaveClass("hidden", "xl:inline");
  fireEvent.click(button);
  expect(openAsk).toHaveBeenCalledOnce();
  spy.mockReturnValue({ isOpen: true, openAsk, close });
  view.rerender(shell());
  expect(button).toHaveAttribute("aria-expanded", "true");
  fireEvent.click(button);
  expect(close).toHaveBeenCalledOnce();
  spy.mockRestore();
});

it("keeps Library reachable when access has not been granted", () => {
  render(shell());
  expect(screen.getByRole("link", { name: "Library" })).toHaveAttribute("href", "/library");
});

it("keeps shell controls in document flow at every width", () => {
  render(shell());
  const controls = screen.getByRole("button", { name: "VI · Switch to Vietnamese" }).parentElement;
  expect(controls).toHaveClass("justify-end", "flex-wrap");
  expect(controls).not.toHaveClass("sm:absolute");
  expect(screen.getByRole("main")).toHaveClass("[--shell-controls:0px]");
});

it("shows write status, reloads without losing text, and dismisses", async () => {
  const { writeStatus } = await import("@/lib/api/write-status");
  const { act } = await import("@testing-library/react");
  const reload = vi.fn();
  render(
    <LocaleProvider>
      <AppShell
        projects={[]}
        currentProject={null}
        pendingApprovals={0}
        simulated={false}
        onProjectChange={() => {}}
        onReload={reload}
      >
        <input aria-label="Draft" />
      </AppShell>
    </LocaleProvider>,
  );
  fireEvent.change(screen.getByLabelText("Draft"), { target: { value: "typed" } });
  const first = Symbol();
  const second = Symbol();
  act(() => writeStatus.retry(first));
  expect(screen.getByText("Connection dropped. Sending again…")).toHaveAttribute("role", "status");
  act(() => {
    writeStatus.retry(second);
    writeStatus.finish(first, "lost");
  });
  expect(screen.getByRole("alert")).toHaveTextContent("The command may not have reached the server");
  fireEvent.click(screen.getByRole("button", { name: "Reload data" }));
  expect(reload).toHaveBeenCalledOnce();
  expect(screen.getByLabelText("Draft")).toHaveValue("typed");
  fireEvent.click(screen.getByRole("button", { name: "Dismiss" }));
  expect(screen.getByText("Connection dropped. Sending again…")).toHaveAttribute("role", "status");
  act(() => writeStatus.finish(second, "success"));
  expect(screen.queryByText("Connection dropped. Sending again…")).not.toBeInTheDocument();
});
it.each([
  [2, "Library · 2 packages to add"],
  [0, "Library"],
])("shows %i packages waiting for the Library in the menu", (count, name) => {
  localStorage.setItem("aegisflow.locale", "en");
  render(
    <LocaleProvider>
      <AppShell
        projects={[]}
        currentProject={null}
        pendingApprovals={3}
        libraryOutside={count}
        simulated={false}
        onProjectChange={() => {}}
      >
        {null}
      </AppShell>
    </LocaleProvider>,
  );
  expect(screen.getByRole("link", { name })).toHaveAttribute("href", "/library");
});
it("groups the console pages as in the menu in both languages", () => {
  render(shell());
  const knowledge = screen.getByRole("group", { name: "AI and knowledge" });
  expect(knowledge).toHaveTextContent("Accounts & models");
  expect(knowledge).toHaveTextContent("Assignments");
  expect(knowledge).toHaveTextContent("Skills");
  fireEvent.click(screen.getByRole("button", { name: "VI · Switch to Vietnamese" }));
  expect(screen.getByRole("group", { name: "AI và kiến thức" })).toHaveTextContent("Tài khoản & model");
});
it("shows the current menu name in the breadcrumb", () => {
  render(shell());
  expect(screen.getByRole("navigation", { name: "Breadcrumb" })).toHaveTextContent("Overview");
});
