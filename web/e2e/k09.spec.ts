import AxeBuilder from "@axe-core/playwright";
import { expect, test } from "@playwright/test";

for (const colorScheme of ["light", "dark"] as const) {
  test(`delivery states are accessible on mobile in ${colorScheme}`, async ({ page }) => {
    await page.setViewportSize({ width: 360, height: 800 });
    await page.emulateMedia({ colorScheme });
    for (const [key, sentence] of [
      ["REQ-076", "Draft pull request #76"],
      ["REQ-077", "The branch was pushed; the pull request wasn't created."],
      ["REQ-075", "Simulated"],
    ] as const) {
      await page.goto(`/runs/${key}`);
      await page.getByRole("tab", { name: /Result/ }).click();
      const heading = page.getByRole("heading", { name: "Delivery", exact: true });
      await expect(heading).toBeVisible();
      await expect(heading.locator("..").getByText(sentence)).toBeVisible();
      expect((await new AxeBuilder({ page }).analyze()).violations).toEqual([]);
      expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
    }
  });
}
