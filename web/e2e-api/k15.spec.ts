import { request } from "@playwright/test";
import { expect, test } from "./support";

/** Máy chủ kiểm thử để lại đúng những gì worker ghi sau khi tạo xong repo và seed. */
async function createdIntent() {
  const port = process.env.E2E_API_PORT ?? "18100";
  const api = await request.newContext({ baseURL: `http://127.0.0.1:${port}` });
  try {
    const response = await api.post("/__test__/fault", { data: { kind: "bootstrap_done" } });
    expect(response.ok()).toBeTruthy();
    return ((await response.json()) as { intentId: string }).intentId;
  } finally {
    await api.dispose();
  }
}

test("previews and compares with creation off, then finishes a created repository into a project", async ({
  page,
  password,
}) => {
  test.setTimeout(60000);
  await page.goto("/login");
  await page.getByLabel("Password", { exact: true }).fill(password);
  await page.getByRole("button", { name: "Sign in", exact: true }).click();
  await expect(page).toHaveURL(/\/overview/);

  const intents: string[] = [];
  page.on("request", (sent) => {
    if (sent.method() === "POST" && sent.url().includes("/bootstrap/intents")) intents.push(sent.url());
  });
  await page.goto("/projects/new");
  await page.getByRole("button", { name: /Create a new repository/ }).click();
  await page.getByLabel("Project name").fill("Demo");
  await page.getByLabel("Package name").fill("demo");
  await page.getByRole("button", { name: "Preview", exact: true }).click();
  await expect(page.getByRole("heading", { name: "Create repository" })).toBeVisible();
  await expect(page.getByText("Repository creation is switched off on this server.")).toBeVisible();
  await expect(page.getByLabel("Owner", { exact: true })).toHaveCount(0);
  await page.getByRole("button", { name: "Keep this preview to compare" }).click();
  await page.getByRole("radio", { name: /^P2/ }).check();
  await page.getByLabel("Integrations", { exact: true }).fill("mail");
  await page.getByRole("button", { name: "Add", exact: true }).click();
  await page.getByRole("button", { name: "Preview", exact: true }).click();
  await page.getByRole("tab", { name: "Comparison" }).click();
  await expect(page.getByText("src/adapters/mail/adapter.ts", { exact: true })).toBeVisible();
  expect(intents).toEqual([]);

  await page.goto(`/projects/new?intent=${await createdIntent()}`);
  await expect(page.getByRole("heading", { name: "Repository creation status" })).toBeVisible();
  await expect(page.getByText("Done", { exact: true })).toBeVisible();
  const steps = page.getByRole("list", { name: "Path to the first request" }).getByRole("listitem");
  await expect(steps.nth(2)).toContainText("Needs attention");
  await page.getByRole("button", { name: "Create the project" }).click();
  await expect(steps.nth(2)).toContainText("The project exists.");
  // Project mới nhận token và quyền ngay trong bước kết nối.
  await expect(steps.nth(3).getByLabel("GitHub token", { exact: true })).toHaveAttribute("type", "password");
  await expect(steps.nth(3).getByRole("button", { name: "Check and save" })).toBeDisabled();
  const view = await page.request.get(
    `/api/v1/bootstrap/intents/${new URL(page.url()).searchParams.get("intent")}`,
  );
  const { projectId } = (await view.json()) as { projectId: string };
  await page.reload();
  await expect(steps.nth(2)).toContainText("The project exists.");
  expect((await page.request.get(`/api/v1/projects/${projectId}/snapshot`)).ok()).toBeTruthy();
});
