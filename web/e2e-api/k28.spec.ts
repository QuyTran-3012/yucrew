import { request, type Page } from "@playwright/test";
import { expect, test } from "./support";

async function fault(kind: string) {
  const port = process.env.E2E_API_PORT ?? "18100";
  const api = await request.newContext({ baseURL: `http://127.0.0.1:${port}` });
  try {
    const response = await api.post("/__test__/fault", { data: { kind } });
    expect(response.ok()).toBeTruthy();
  } finally {
    await api.dispose();
  }
}

async function signIn(page: Page, password: string) {
  await page.addInitScript(() => localStorage.setItem("aegisflow.locale", "en"));
  await page.goto("/login");
  await page.getByLabel("Password", { exact: true }).fill(password);
  await page.getByRole("button", { name: "Sign in", exact: true }).click();
  await expect(page).toHaveURL(/\/overview/);
}

const row = (page: Page, name: string) =>
  page
    .locator("section")
    .filter({ has: page.getByRole("heading", { name: "Services", exact: true }) })
    .locator("div.grid")
    .filter({ has: page.locator("strong", { hasText: name }) });

test("owner manages the stored report and sees a lost connection", async ({ page, context, password }) => {
  await fault("system_report");
  await signIn(page, password);
  await page.goto("/admin/system");
  const worker = row(page, "Worker");
  const preview = row(page, "Preview");
  await expect(worker).toContainText("Running");
  await expect(preview).toContainText("Stopped");
  await expect(preview).toContainText("In progress");
  const second = await context.newPage();
  await second.goto("/admin/system");
  await row(second, "Worker").getByRole("button", { name: "Restart" }).click();
  await worker.getByRole("button", { name: "Restart" }).click();
  const submission = page.waitForResponse(
    (response) =>
      response.url().endsWith("/system/services/worker/restart") && response.request().method() === "POST",
  );
  await page.getByRole("dialog").getByRole("button", { name: "Restart" }).click();
  expect((await submission).request().postDataJSON()).toEqual({ mode: "wait" });
  await expect(worker).toContainText("In progress");
  await second.getByRole("dialog").getByRole("button", { name: "Restart" }).click();
  await expect(second.getByRole("dialog")).toContainText("A command is already running.");
  await second.close();
  await fault("system_stale");
  await page.reload();
  await expect(
    page.getByRole("status").filter({ hasText: /The Docker manager is not responding/ }),
  ).toBeVisible();
  await expect(worker.getByRole("button", { name: "Restart" })).toBeDisabled();
  await expect(worker.getByRole("button", { name: "Log" })).toBeDisabled();
  await page.setViewportSize({ width: 375, height: 900 });
  expect(await page.evaluate(() => document.documentElement.scrollWidth - innerWidth)).toBeLessThanOrEqual(0);
});

test("a server without a report explains the host installation", async ({ page, password }) => {
  await signIn(page, password);
  await page.goto("/admin/system");
  await expect(
    page
      .getByRole("status")
      .filter({ hasText: "This installation runs on the host and cannot be managed here." }),
  ).toBeVisible();
});
