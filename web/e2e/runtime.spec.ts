import AxeBuilder from "@axe-core/playwright";
import { expect, test } from "@playwright/test";
for (const width of [1280, 390]) {
  for (const colorScheme of ["light", "dark"] as const) {
    test(`runtime is readable and accessible at ${width} in ${colorScheme}`, async ({ page }) => {
      await page.setViewportSize({ width, height: 800 });
      await page.emulateMedia({ colorScheme });
      await page.goto("/workspace/runtime");
      await expect(page.getByRole("heading", { name: "Accounts & models" })).toBeVisible();
      await page.getByRole("tab", { name: /CLI and scheduling/ }).click();
      await expect(page.getByRole("cell", { name: "Claude Code on Linux", exact: true })).toBeVisible();
      await page.getByRole("tab", { name: "Accounts" }).click();
      await expect(page.getByRole("heading", { name: "Switch account when quota runs out" })).toBeVisible();
      await page.getByRole("tab", { name: /CLI and scheduling/ }).click();
      await page.getByRole("region", { name: "Command line tools" }).focus();
      await expect(page.getByRole("region", { name: "Command line tools" })).toBeFocused();
      await page.getByRole("tab", { name: "Accounts" }).click();
      await page
        .getByRole("button", { name: /^Models / })
        .first()
        .click();
      expect((await new AxeBuilder({ page }).analyze()).violations).toEqual([]);
      expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
    });
  }
}
