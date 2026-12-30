import AxeBuilder from "@axe-core/playwright";
import { expect, test } from "@playwright/test";

test("K12 limit changes, cost drilldown, and project scope", async ({ page }) => {
  await page.goto("/cost?by=request&range=all");
  await expect(page.getByRole("heading", { name: "Cost", exact: true })).toBeVisible();

  await page.getByRole("button", { name: "Change", exact: true }).click();
  await page.getByLabel("New daily limit").fill("1");
  await page.getByLabel("Alert percent").fill("70");
  await page.getByLabel("Reason", { exact: true }).fill("K12 browser check");
  await expect(page.getByText(/spent.*held/i)).toBeVisible();
  await page.getByRole("button", { name: "Save limit", exact: true }).click();
  await expect(page.getByText("Confirm the warning before saving.", { exact: true })).toBeVisible();
  await page.getByLabel("I understand and confirm this lower limit.").check();
  await page.getByRole("button", { name: "Save limit", exact: true }).click();
  await expect(page.getByText("Daily limit saved.", { exact: true })).toBeVisible();
  await expect(page.getByText(/K12 browser check/)).toBeVisible();

  await page.getByLabel("Group by").selectOption("request");
  await page.getByLabel("Range").selectOption("all");
  const first = page.locator("tbody tr").first();
  await first.getByRole("button").click();
  const attemptLink = page.getByRole("link", { name: "Open attempt", exact: true }).first();
  await expect(attemptLink).toBeVisible();
  await attemptLink.click();
  await expect(page).toHaveURL(/\/runs\/.*attemptId=/);
  await page.goBack();
  await expect(page).toHaveURL(/\/cost\?by=request&range=all/);
  await expect(page.getByLabel("Group by")).toHaveValue("request");
  await expect(page.getByLabel("Range")).toHaveValue("all");

  await page.getByLabel("Scope").selectOption("all");
  await page.getByLabel("Group by").selectOption("project");
  await page.locator("tbody button").first().click();
  await expect(page.getByLabel("Scope")).toHaveValue("project");
});

for (const width of [1440, 1024, 390]) {
  for (const colorScheme of ["light", "dark"] as const) {
    test(`Cost open row and form pass accessibility at ${width} in ${colorScheme}`, async ({ page }) => {
      await page.setViewportSize({ width, height: 850 });
      await page.emulateMedia({ colorScheme });
      await page.goto("/cost?by=stage&range=all");
      await page.locator("tbody tr").first().getByRole("button").click();
      expect((await new AxeBuilder({ page }).analyze()).violations).toEqual([]);
      expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
      await page.getByRole("button", { name: "Change", exact: true }).click();
      expect((await new AxeBuilder({ page }).analyze()).violations).toEqual([]);
      expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
    });

    test(`Runtime passes accessibility at ${width} in ${colorScheme}`, async ({ page }) => {
      await page.setViewportSize({ width, height: 850 });
      await page.emulateMedia({ colorScheme });
      await page.goto("/workspace/runtime");
      await expect(page.getByRole("heading", { name: "Accounts & models" })).toBeVisible();
      expect((await new AxeBuilder({ page }).analyze()).violations).toEqual([]);
      expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
    });
  }
}
