import AxeBuilder from "@axe-core/playwright";
import type { Page } from "@playwright/test";
import { join } from "node:path";
import { budgetFault, expect, test } from "./support";

type Snapshot = {
  requests: { title: string; data: { request_id: string; key: string } }[];
  stageRuns: { data: { request_id: string; stage_run_id: string } }[];
  attempts: {
    data: { stage_run_id: string };
    usage: { input_total: number | null; output_total: number | null }[] | null;
  }[];
};
const base = "/api/v1/projects/fixture-workspace";

async function snapshot(page: Page): Promise<Snapshot> {
  const response = await page.request.get(`${base}/snapshot`);
  expect(response.ok()).toBeTruthy();
  return response.json() as Promise<Snapshot>;
}
async function createRequest(page: Page, password: string, title: string) {
  await page.goto("/login");
  await page.getByLabel("Password", { exact: true }).fill(password);
  await page.getByRole("button", { name: "Sign in", exact: true }).click();
  await expect(page).toHaveURL(/\/overview/);
  await page.goto("/requests");
  await page.getByRole("combobox", { name: "Project", exact: true }).selectOption({ label: "Notes" });
  await page.getByRole("button", { name: "New request", exact: true }).click();
  const dialog = page.getByRole("dialog");
  await dialog.getByLabel("Title", { exact: true }).fill(title);
  await dialog.getByRole("radio", { name: /Small change/ }).check();
  await dialog.getByRole("button", { name: "Create request", exact: true }).click();
  await expect(page.getByRole("heading", { name: title, exact: false, level: 1 })).toBeVisible();
  const request = (await snapshot(page)).requests.find((item) => item.title === title);
  expect(request).toBeDefined();
  return request!.data;
}
async function accessible(page: Page) {
  const result = await new AxeBuilder({ page }).analyze();
  expect(result.violations.filter((v) => v.impact === "serious" || v.impact === "critical")).toEqual([]);
}
async function shot(page: Page, name: string) {
  if (process.env.SHOTS) await page.screenshot({ path: join(process.env.SHOTS, name), fullPage: true });
}
function awaiting(text: string) {
  const match = text.match(/Awaiting reconciliation: ([\d,.]+)([kM])?/);
  if (!match) throw new Error("Project budget is missing its awaiting amount");
  return Number(match[1].replaceAll(",", "")) * (match[2] === "M" ? 1000000 : match[2] === "k" ? 1000 : 1);
}

test("budget block can be raised and retried; cost matches trace", async ({ page, password }) => {
  test.setTimeout(120000);
  const request = await createRequest(page, password, "Budget recovery check");
  const approval = page.getByRole("link", { name: "View pending approval", exact: true });
  await expect(approval).toBeVisible({ timeout: 40000 });
  const response = await page.request.get(
    `${base}/budget?requestId=${encodeURIComponent(request.request_id)}`,
  );
  expect(response.ok()).toBeTruthy();
  const budget = (await response.json()) as { funds: { scope: string; spent: number }[] };
  const fund = budget.funds.find((item) => item.scope === "request");
  expect(fund).toBeDefined();
  await budgetFault("request_budget", request.request_id, fund!.spent + 1);
  await approval.click();
  await page.getByRole("button", { name: /Approve plan v/ }).click();
  await expect(page.getByText("Decision recorded", { exact: true })).toBeVisible();
  await page.goto(`/runs/${encodeURIComponent(request.key)}`);
  await expect(page.getByText("The request token budget ran out.", { exact: true })).toBeVisible({
    timeout: 40000,
  });
  await expect(page.getByText(/^Request budget: Used:/)).toBeVisible();
  await expect(page.getByText(/^Daily project budget: Used:/)).toBeVisible();
  await accessible(page);
  await shot(page, "k05-blocked.png");
  await page.getByRole("button", { name: "Raise limit", exact: true }).click();
  const dialog = page.getByRole("dialog", { name: "Raise limit" });
  await dialog.getByLabel("New limit", { exact: true }).fill("800000");
  await shot(page, "k05-raise.png");
  await dialog.getByRole("button", { name: "Save limit", exact: true }).click();
  await expect(page.getByText("Limit raised. Retry continues the request.", { exact: true })).toBeVisible();
  await page.goto(`/requests/${encodeURIComponent(request.key)}`);
  await page.getByRole("button", { name: "Retry", exact: true }).click();
  await expect(page.getByRole("status").filter({ hasText: "Recorded." })).toBeVisible();
  await page.goto(`/runs/${encodeURIComponent(request.key)}`);
  const gate = page
    .getByRole("list", { name: "Timeline" })
    .getByRole("listitem")
    .filter({ hasText: "Gate PR" });
  await expect(gate.getByRole("link")).toBeVisible({ timeout: 40000 });
  const trace = await snapshot(page);
  const runs = new Set(
    trace.stageRuns.filter((r) => r.data.request_id === request.request_id).map((r) => r.data.stage_run_id),
  );
  const records = trace.attempts.filter((a) => runs.has(a.data.stage_run_id)).flatMap((a) => a.usage ?? []);
  expect(records.length).toBeGreaterThan(0);
  expect(records.every((record) => record.input_total !== null && record.output_total !== null)).toBeTruthy();
  const total = records.reduce((sum, record) => sum + record.input_total! + record.output_total!, 0);
  await page.goto("/cost?by=request&range=today");
  const row = page
    .getByRole("row")
    .filter({ has: page.getByRole("button", { name: "Budget recovery check", exact: true }) });
  await expect(row).toBeVisible();
  await expect(row.getByRole("cell").nth(1)).toHaveText(new Intl.NumberFormat("en").format(total));
});

test("unknown usage can be reconciled and releases the project budget", async ({ page, password }) => {
  test.setTimeout(120000);
  const request = await createRequest(page, password, "Reconciliation check");
  await budgetFault("usage_unknown", request.request_id);
  await page.goto("/cost?by=request&range=today");
  await page.getByRole("tab", { name: /Reconciliation/ }).click();
  const section = page
    .locator("section")
    .filter({ has: page.getByRole("heading", { name: "Waiting for reconciliation", exact: true }) });
  const row = section
    .locator("div.flex")
    .filter({ hasText: "Reconciliation check" })
    .filter({ has: page.getByRole("button", { name: "Enter actual tokens", exact: true }) });
  await expect(row).toContainText("Held tokens: 50,000");
  await page.getByRole("tab", { name: "Budget and usage" }).click();
  const project = page
    .locator("div")
    .filter({ has: page.getByRole("heading", { name: "Project daily budget", exact: true }) })
    .filter({ has: page.getByRole("meter", { name: "Used", exact: true }) })
    .last();
  await expect(project).toContainText("Awaiting reconciliation:");
  const before = awaiting(await project.innerText());
  expect(before).toBeGreaterThanOrEqual(50000);
  await accessible(page);
  await shot(page, "k05-cost.png");
  await page.getByRole("tab", { name: /Reconciliation/ }).click();
  await row.getByRole("button", { name: "Enter actual tokens", exact: true }).click();
  const dialog = page.getByRole("dialog", { name: "Enter actual tokens" });
  await dialog.getByLabel("Actual tokens", { exact: true }).fill("1200");
  await dialog.getByRole("button", { name: "Save", exact: true }).click();
  await expect(row).toHaveCount(0);
  await page.getByRole("tab", { name: "Budget and usage" }).click();
  await expect.poll(async () => awaiting(await project.innerText()), { timeout: 20000 }).toBeLessThan(before);
});
