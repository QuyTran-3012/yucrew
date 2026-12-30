import AxeBuilder from "@axe-core/playwright";
import { expect, test } from "@playwright/test";

for (const width of [1440, 1024, 390]) {
  test(`fleet navigation, filter and accessibility at ${width}`, async ({ page }) => {
    await page.setViewportSize({ width, height: 900 });
    await page.goto("/overview");
    const link = page.getByRole("link", { name: "Agent fleet", exact: true });
    await link.click();
    await expect(page).toHaveURL(/\/fleet(?:\?|$)/);
    await expect(page.getByRole("heading", { level: 1, name: "Agent fleet" })).toBeVisible();
    const table = page.getByRole("region", { name: "Agent fleet" });
    await expect(table).toBeVisible();
    const project = page.getByRole("main").getByLabel("Project", { exact: true });
    const options = project.locator("option");
    expect(await options.count()).toBeGreaterThan(1);
    await project.selectOption({ index: 1 });
    await expect(page).toHaveURL(/project=/);
    await expect(table).toBeVisible();
    expect((await new AxeBuilder({ page }).analyze()).violations).toEqual([]);
  });
}
