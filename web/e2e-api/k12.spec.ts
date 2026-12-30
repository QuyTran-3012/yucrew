import { expect, test } from "./support";

const base = "/api/v1/projects/fixture-workspace";

test("concurrent limit editors recover from stale revision and project totals reconcile", async ({
  page,
  password,
  context,
}) => {
  test.setTimeout(60000);
  await page.goto("/login");
  await page.getByLabel("Password", { exact: true }).fill(password);
  await page.getByRole("button", { name: "Sign in", exact: true }).click();
  await expect(page).toHaveURL(/\/overview/);

  await page.goto("/cost");
  await expect(page.getByRole("heading", { name: "Cost", exact: true })).toBeVisible();
  const second = await context.newPage();
  await second.goto("/cost");
  await expect(second.getByRole("button", { name: "Change", exact: true })).toBeVisible();
  await page.getByRole("button", { name: "Change", exact: true }).click();
  await second.getByRole("button", { name: "Change", exact: true }).click();
  await page.getByLabel("New daily limit").fill("700000");
  await page.getByLabel("Alert percent").fill("75");
  await page.getByLabel("Reason", { exact: true }).fill("First K12 save");
  await page.getByRole("button", { name: "Save limit", exact: true }).click();
  await expect(page.getByText("Daily limit saved.", { exact: true })).toBeVisible();

  await second.getByLabel("New daily limit").fill("800000");
  await second.getByLabel("Alert percent").fill("85");
  await second.getByLabel("Reason", { exact: true }).fill("Second K12 save");
  await second.getByRole("button", { name: "Save limit", exact: true }).click();
  await expect(second.getByText(/limit changed elsewhere/i)).toBeVisible();
  await expect(second.getByLabel("New daily limit")).toHaveValue("800000");
  await expect(second.getByText(/Daily limit: 700,000/)).toBeVisible();
  await second.getByRole("button", { name: "Save limit", exact: true }).click();
  await expect(second.getByText("Daily limit saved.", { exact: true })).toBeVisible();
  await expect(second.getByText("First K12 save")).toBeVisible();
  await expect(second.getByText("Second K12 save")).toBeVisible();

  const all = await page.request.get("/api/v1/usage/summary?by=project");
  expect(all.ok()).toBeTruthy();
  const projectRows = ((await all.json()) as { items: { key: string; spent: number | null }[] }).items;
  const ownRow = projectRows.find((row) => row.key === "fixture-workspace");
  expect(ownRow).toBeDefined();
  const own = await page.request.get(`${base}/usage/summary?by=cli`);
  expect(own.ok()).toBeTruthy();
  const ownTotal = ((await own.json()) as { total: { spent: number | null } }).total;
  expect(ownRow!.spent).toBe(ownTotal.spent);
  await second.close();
});
