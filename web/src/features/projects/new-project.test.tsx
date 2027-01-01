import { webcrypto } from "node:crypto";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { expect, it, vi } from "vitest";
vi.mock("@xyflow/react", () => ({
  ReactFlow: ({ children }: { children: React.ReactNode }) => <div>{children}</div>,
  Background: () => null,
}));
import { createHarness } from "@/lib/fixture/test-harness";
import { LocaleProvider } from "@/lib/i18n/provider";
import { StudioProvider } from "@/lib/studio-provider";
import { NewProject } from "./new-project";
Object.defineProperty(globalThis.crypto, "subtle", { value: webcrypto.subtle, configurable: true });

function renderTemplate(node: React.ReactNode) {
  const result = render(node);
  fireEvent.click(screen.getByRole("button", { name: /Create a new repository/ }));
  return result;
}

it("keeps an outdated preview readable and compares choices", async () => {
  const h = createHarness();
  renderTemplate(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <NewProject />
      </StudioProvider>
    </LocaleProvider>,
  );
  fireEvent.change(await screen.findByLabelText("Project name"), { target: { value: "Demo" } });
  fireEvent.change(screen.getByLabelText("Package name"), { target: { value: "demo" } });
  fireEvent.click(screen.getByRole("button", { name: "Preview" }));
  expect(await screen.findByText(/nothing was created/i)).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "Keep this preview to compare" }));
  fireEvent.click(screen.getByRole("radio", { name: /^P2/ }));
  expect(screen.getByText("Preview is out of date")).toBeInTheDocument();
  fireEvent.change(screen.getByLabelText("Integrations"), { target: { value: "mail" } });
  fireEvent.click(screen.getByRole("button", { name: "Add" }));
  fireEvent.click(screen.getByRole("button", { name: "Preview" }));
  fireEvent.mouseDown(await screen.findByRole("tab", { name: "Comparison" }), { button: 0 });
  expect(await screen.findByRole("heading", { name: "Comparison" })).toBeInTheDocument();
  expect(screen.getByText("src/adapters/mail/index.ts")).toBeInTheDocument();
});

it("refuses duplicates and a missing domain", async () => {
  const h = createHarness();
  renderTemplate(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <NewProject />
      </StudioProvider>
    </LocaleProvider>,
  );
  fireEvent.change(await screen.findByLabelText("Project name"), { target: { value: "Demo" } });
  fireEvent.change(screen.getByLabelText("Package name"), { target: { value: "demo" } });
  fireEvent.click(screen.getByRole("radio", { name: /^P3/ }));
  fireEvent.click(screen.getByRole("button", { name: "Preview" }));
  expect(screen.getByText("Add at least one domain.")).toBeInTheDocument();
  fireEvent.change(screen.getByLabelText("Domains"), { target: { value: "sales" } });
  fireEvent.click(screen.getByRole("button", { name: "Add" }));
  fireEvent.change(screen.getByLabelText("Domains"), { target: { value: "sales" } });
  fireEvent.click(screen.getByRole("button", { name: "Add" }));
  expect(screen.getByText(/Duplicate value/)).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "Remove sales" }));
  expect(screen.queryByRole("button", { name: "Remove sales" })).not.toBeInTheDocument();
});

it("does not replace a newer preview with an older response", async () => {
  const h = createHarness();
  const original = h.client.bootstrapPreview.bind(h.client);
  let resolveOld!: (value: Awaited<ReturnType<typeof original>>) => void;
  vi.spyOn(h.client, "bootstrapPreview").mockImplementationOnce(
    () =>
      new Promise((resolve) => {
        resolveOld = resolve;
      }),
  );
  renderTemplate(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <NewProject />
      </StudioProvider>
    </LocaleProvider>,
  );
  fireEvent.change(await screen.findByLabelText("Project name"), { target: { value: "Demo" } });
  fireEvent.change(screen.getByLabelText("Package name"), { target: { value: "demo" } });
  fireEvent.click(screen.getByRole("button", { name: "Preview" }));
  fireEvent.click(screen.getByRole("radio", { name: /^P2/ }));
  fireEvent.change(screen.getByLabelText("Integrations"), { target: { value: "mail" } });
  fireEvent.click(screen.getByRole("button", { name: "Add" }));
  fireEvent.click(screen.getByRole("button", { name: "Preparing preview…" }));
  fireEvent.click(await screen.findByRole("button", { name: /src\/adapters\/mail\/index.ts/ }));
  expect((await screen.findAllByText(/src\/adapters\/mail\/index.ts/)).length).toBeGreaterThan(0);
  const old = await original({
    template: "next-web",
    version: "1.0.1",
    profile: "P1",
    options: { project_name: "Demo", package_name: "demo", description: "", integrations: [], domains: [] },
  });
  await act(async () => {
    resolveOld(old);
  });
  expect(screen.getAllByText(/src\/adapters\/mail\/index.ts/).length).toBeGreaterThan(0);
});

it("shows server field errors and renders file content as text", async () => {
  const h = createHarness();
  const original = h.client.bootstrapPreview.bind(h.client);
  vi.spyOn(h.client, "bootstrapPreview")
    .mockRejectedValueOnce(Object.assign(new Error("invalid_option"), { input: "package_name" }))
    .mockImplementation(async (input) => {
      const result = await original(input);
      result.files[0].content = "<img src=x onerror=alert(1)>";
      result.creation = "available";
      return result;
    });
  const { container } = renderTemplate(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <NewProject />
      </StudioProvider>
    </LocaleProvider>,
  );
  fireEvent.change(await screen.findByLabelText("Project name"), { target: { value: "Demo" } });
  fireEvent.change(screen.getByLabelText("Package name"), { target: { value: "demo" } });
  fireEvent.click(screen.getByRole("button", { name: "Preview" }));
  expect(await screen.findByText("Check this value against the template rules.")).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "Preview" }));
  expect(await screen.findByText(/requires a separate confirmation/)).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: /page.tsx/ }));
  expect(screen.getByText("<img src=x onerror=alert(1)>")).toBeInTheDocument();
  expect(container.querySelector("img")).toBeNull();
});

it.each([
  ["templates_unavailable", "Templates are unavailable on this installation."],
  ["response_lost", "Connection lost. Try again."],
  ["session_required", "Your session ended. Sign in again."],
])("shows %s while loading templates", async (code, message) => {
  const h = createHarness();
  vi.spyOn(h.client, "bootstrapTemplates").mockRejectedValue(new Error(code));
  renderTemplate(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <NewProject />
      </StudioProvider>
    </LocaleProvider>,
  );
  expect(await screen.findByText(message)).toBeInTheDocument();
});

it("shows an empty template list", async () => {
  const h = createHarness();
  vi.spyOn(h.client, "bootstrapTemplates").mockResolvedValue([]);
  renderTemplate(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <NewProject />
      </StudioProvider>
    </LocaleProvider>,
  );
  expect(await screen.findByText("No templates available.")).toBeInTheDocument();
});

it("validates on blur and supports keyboard list editing with a limit", async () => {
  const h = createHarness();
  renderTemplate(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <NewProject />
      </StudioProvider>
    </LocaleProvider>,
  );
  const name = await screen.findByLabelText("Package name");
  fireEvent.blur(name);
  expect(screen.getByText("Check this value against the template rules.")).toBeInTheDocument();
  fireEvent.click(screen.getByRole("radio", { name: /^P2/ }));
  const list = screen.getByLabelText("Integrations");
  for (let i = 0; i < 20; i++) {
    fireEvent.change(list, { target: { value: `item-${i}` } });
    fireEvent.keyDown(list, { key: "Enter" });
  }
  fireEvent.change(list, { target: { value: "extra" } });
  fireEvent.keyDown(list, { key: "Enter" });
  expect(screen.getByText(/at most 20/)).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Remove extra" })).not.toBeInTheDocument();
});

it("shows unavailable file reasons and permission differences", async () => {
  const h = createHarness();
  const original = h.client.bootstrapPreview.bind(h.client);
  vi.spyOn(h.client, "bootstrapPreview").mockImplementation(async (input) => {
    const result = await original(input);
    result.files[0].content = null;
    result.files[0].reason = "too_large";
    return result;
  });
  vi.spyOn(h.client, "bootstrapCompare").mockResolvedValue({
    added: [],
    removed: [],
    changed: [],
    commands: ["build"],
    hosts: ["example.invalid"],
    rules: ["boundary"],
    skills: ["skill"],
  });
  renderTemplate(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <NewProject />
      </StudioProvider>
    </LocaleProvider>,
  );
  fireEvent.change(await screen.findByLabelText("Project name"), { target: { value: "Demo" } });
  fireEvent.change(screen.getByLabelText("Package name"), { target: { value: "demo" } });
  fireEvent.click(screen.getByRole("button", { name: "Preview" }));
  fireEvent.click(await screen.findByRole("button", { name: /page.tsx/ }));
  expect(screen.getByText(/File is too large to display/)).toBeInTheDocument();
  fireEvent.mouseDown(screen.getByRole("tab", { name: "Structure" }), { button: 0 });
  expect(screen.getByText(/must not import/)).toBeInTheDocument();
  fireEvent.mouseDown(screen.getByRole("tab", { name: "Permissions" }), { button: 0 });
  expect(screen.getByText(/Download packages/)).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "Keep this preview to compare" }));
  fireEvent.click(screen.getByRole("button", { name: "Preview" }));
  fireEvent.mouseDown(await screen.findByRole("tab", { name: "Comparison" }), { button: 0 });
  expect(await screen.findByText("example.invalid")).toBeInTheDocument();
  expect(screen.getByText("boundary")).toBeInTheDocument();
  expect(screen.getByText("skill")).toBeInTheDocument();
});

it("rejects a half-typed invalid integration before requesting a preview", async () => {
  const h = createHarness();
  const preview = vi.spyOn(h.client, "bootstrapPreview");
  renderTemplate(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <NewProject />
      </StudioProvider>
    </LocaleProvider>,
  );
  fireEvent.change(await screen.findByLabelText("Project name"), { target: { value: "Demo" } });
  fireEvent.change(screen.getByLabelText("Package name"), { target: { value: "demo" } });
  fireEvent.click(screen.getByRole("radio", { name: /^P2/ }));
  fireEvent.change(screen.getByLabelText("Integrations"), { target: { value: "Mail" } });
  fireEvent.click(screen.getByRole("button", { name: "Preview" }));
  expect(preview).not.toHaveBeenCalled();
  expect(screen.getByText(/small letters/i)).toBeInTheDocument();
});

it("sends only the list for the chosen profile", async () => {
  const h = createHarness();
  const spy = vi.spyOn(h.client, "bootstrapPreview");
  renderTemplate(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <NewProject />
      </StudioProvider>
    </LocaleProvider>,
  );
  fireEvent.change(await screen.findByLabelText("Project name"), { target: { value: "Demo" } });
  fireEvent.change(screen.getByLabelText("Package name"), { target: { value: "demo" } });
  fireEvent.click(screen.getByRole("button", { name: "Preview" }));
  expect(spy.mock.calls[0][0].options).not.toHaveProperty("domains");
  expect(spy.mock.calls[0][0].options).not.toHaveProperty("integrations");
});

it("shows that repository creation is switched off after a preview", async () => {
  const h = createHarness();
  renderTemplate(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <NewProject />
      </StudioProvider>
    </LocaleProvider>,
  );
  fireEvent.change(await screen.findByLabelText("Project name"), { target: { value: "Demo" } });
  fireEvent.change(screen.getByLabelText("Package name"), { target: { value: "demo" } });
  fireEvent.click(screen.getByRole("button", { name: "Preview" }));
  expect(await screen.findByRole("heading", { name: "Create repository" })).toBeInTheDocument();
  expect(screen.getByText("Repository creation is switched off on this server.")).toBeInTheDocument();
  expect(screen.queryByLabelText("Owner")).not.toBeInTheDocument();
});

it("removes agreement when the target changes", async () => {
  const h = createHarness({ scenario: "pending" });
  renderTemplate(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <NewProject />
      </StudioProvider>
    </LocaleProvider>,
  );
  fireEvent.change(await screen.findByLabelText("Project name"), { target: { value: "Demo" } });
  fireEvent.change(screen.getByLabelText("Package name"), { target: { value: "demo" } });
  fireEvent.click(screen.getByRole("button", { name: "Preview" }));
  fireEvent.change(await screen.findByLabelText("Owner"), { target: { value: "example" } });
  fireEvent.click(screen.getByRole("button", { name: "Check" }));
  fireEvent.click(
    await screen.findByRole("checkbox", { name: /Create the private repository example\/demo/i }),
  );
  expect(screen.getByRole("button", { name: "Create repository" })).toBeInTheDocument();
  fireEvent.change(screen.getByLabelText("Owner"), { target: { value: "other" } });
  expect(screen.queryByRole("button", { name: "Create repository" })).not.toBeInTheDocument();
});

it("explains an invalid target without showing server text", async () => {
  const h = createHarness({ scenario: "pending" });
  vi.spyOn(h.client, "bootstrapTarget").mockRejectedValue(new Error("invalid_target"));
  renderTemplate(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <NewProject />
      </StudioProvider>
    </LocaleProvider>,
  );
  fireEvent.change(await screen.findByLabelText("Project name"), { target: { value: "Demo" } });
  fireEvent.change(screen.getByLabelText("Package name"), { target: { value: "demo" } });
  fireEvent.click(screen.getByRole("button", { name: "Preview" }));
  fireEvent.click(await screen.findByRole("button", { name: "Check" }));
  expect(await screen.findByText("Check the owner, repository name and branch.")).toBeInTheDocument();
  expect(screen.queryByText("invalid_target")).not.toBeInTheDocument();
});

it("reuses the agreement key after a lost response", async () => {
  const h = createHarness({ scenario: "pending" });
  const agree = vi.spyOn(h.client, "agreeBootstrap").mockRejectedValue(new Error("response_lost"));
  renderTemplate(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <NewProject />
      </StudioProvider>
    </LocaleProvider>,
  );
  fireEvent.change(await screen.findByLabelText("Project name"), { target: { value: "Demo" } });
  fireEvent.change(screen.getByLabelText("Package name"), { target: { value: "demo" } });
  fireEvent.click(screen.getByRole("button", { name: "Preview" }));
  fireEvent.change(await screen.findByLabelText("Owner"), { target: { value: "example" } });
  fireEvent.click(screen.getByRole("button", { name: "Check" }));
  fireEvent.click(
    await screen.findByRole("checkbox", { name: /Create the private repository example\/demo/i }),
  );
  fireEvent.click(screen.getByRole("button", { name: "Create repository" }));
  await screen.findByRole("alert");
  fireEvent.click(screen.getByRole("button", { name: "Create repository" }));
  await vi.waitFor(() => expect(agree).toHaveBeenCalledTimes(2));
  expect(agree.mock.calls[0][1]).toBe(agree.mock.calls[1][1]);
});

it.each(["consent_changed", "target_taken"])("requires a new check after %s", async (code) => {
  const h = createHarness({ scenario: "pending" });
  vi.spyOn(h.client, "agreeBootstrap").mockRejectedValue(new Error(code));
  renderTemplate(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <NewProject />
      </StudioProvider>
    </LocaleProvider>,
  );
  fireEvent.change(await screen.findByLabelText("Project name"), { target: { value: "Demo" } });
  fireEvent.change(screen.getByLabelText("Package name"), { target: { value: "demo" } });
  fireEvent.click(screen.getByRole("button", { name: "Preview" }));
  fireEvent.change(await screen.findByLabelText("Owner"), { target: { value: "example" } });
  fireEvent.click(screen.getByRole("button", { name: "Check" }));
  fireEvent.click(await screen.findByRole("checkbox", { name: /Create the private repository/ }));
  fireEvent.click(screen.getByRole("button", { name: "Create repository" }));
  expect(await screen.findByRole("alert")).toBeInTheDocument();
  expect(screen.queryByRole("checkbox", { name: /Create the private repository/ })).not.toBeInTheDocument();
});

it("prevents duplicate checks and hides unknown errors", async () => {
  const h = createHarness({ scenario: "pending" });
  let reject!: (error: Error) => void;
  const check = vi.spyOn(h.client, "bootstrapTarget").mockImplementation(
    () =>
      new Promise((_, fail) => {
        reject = fail;
      }),
  );
  renderTemplate(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <NewProject />
      </StudioProvider>
    </LocaleProvider>,
  );
  fireEvent.change(await screen.findByLabelText("Project name"), { target: { value: "Demo" } });
  fireEvent.change(screen.getByLabelText("Package name"), { target: { value: "demo" } });
  fireEvent.click(screen.getByRole("button", { name: "Preview" }));
  fireEvent.click(await screen.findByRole("button", { name: "Check" }));
  expect(screen.getByRole("button", { name: "Checking…" })).toBeDisabled();
  expect(check).toHaveBeenCalledTimes(1);
  await act(async () => reject(new Error("unrecognized_code")));
  expect(screen.queryByText("unrecognized_code")).not.toBeInTheDocument();
  expect(screen.getByText(/Could not check or create/)).toBeInTheDocument();
});

it("maps the API validation code to the target guidance", async () => {
  const h = createHarness({ scenario: "pending" });
  vi.spyOn(h.client, "bootstrapTarget").mockRejectedValue(new Error("invalid_request"));
  renderTemplate(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <NewProject />
      </StudioProvider>
    </LocaleProvider>,
  );
  fireEvent.change(await screen.findByLabelText("Project name"), { target: { value: "Demo" } });
  fireEvent.change(screen.getByLabelText("Package name"), { target: { value: "demo" } });
  fireEvent.click(screen.getByRole("button", { name: "Preview" }));
  fireEvent.click(await screen.findByRole("button", { name: "Check" }));
  expect(await screen.findByText("Check the owner, repository name and branch.")).toBeInTheDocument();
});

it("opens the status of a repository creation from its link, without the choice first", async () => {
  window.history.replaceState(null, "", "/projects/new?intent=intent-from-link");
  try {
    const h = createHarness();
    const load = vi.spyOn(h.client, "bootstrapIntent");
    render(
      <LocaleProvider>
        <StudioProvider client={h.client}>
          <NewProject />
        </StudioProvider>
      </LocaleProvider>,
    );
    await waitFor(() => expect(load).toHaveBeenCalledWith("intent-from-link"));
    expect(screen.queryByRole("button", { name: /existing repository/i })).not.toBeInTheDocument();
  } finally {
    window.history.replaceState(null, "", "/projects/new");
  }
});

it("explains design, approval and scaffold before previewing", async () => {
  renderTemplate(
    <LocaleProvider>
      <StudioProvider client={createHarness().client}>
        <NewProject />
      </StudioProvider>
    </LocaleProvider>,
  );
  expect(await screen.findByText(/design and review first.*approve.*scaffold/i)).toBeVisible();
});
