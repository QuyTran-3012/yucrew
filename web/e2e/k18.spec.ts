import AxeBuilder from "@axe-core/playwright";
import { expect, test } from "@playwright/test";

for (const colorScheme of ["light", "dark"] as const) {
  test(`the plan gate names the command-line tool on mobile in ${colorScheme}`, async ({ page }) => {
    await page.setViewportSize({ width: 360, height: 800 });
    await page.emulateMedia({ colorScheme });
    await page.goto("/approvals/AP-PLAN-1");
    const heading = page.getByRole("heading", { name: "Command-line tools" });
    await expect(heading).toBeVisible();
    await expect(page.getByText("CLI: claude")).toBeVisible();
    await expect(page.getByText("Ready to use.")).toBeVisible();
    await heading.scrollIntoViewIfNeeded();
    if (process.env.SHOT) await page.screenshot({ path: `${process.env.SHOT}-${colorScheme}.png` });
    expect((await new AxeBuilder({ page }).analyze()).violations).toEqual([]);
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  });
}
