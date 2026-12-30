import AxeBuilder from "@axe-core/playwright";
import { expect, test } from "@playwright/test";
for (const colorScheme of ["light", "dark"] as const) {
  test(`test reports are accessible on mobile in ${colorScheme}`, async ({ page }) => {
    await page.setViewportSize({ width: 360, height: 800 });
    await page.emulateMedia({ colorScheme });
    for (const [key, sentence] of [
      ["REQ-071", "Everything required is proven."],
      ["REQ-073", "Complete the following before opening a pull request."],
      ["REQ-079", "Checks haven't run yet."],
    ] as const) {
      await page.goto(`/runs/${key}`);
      await page.getByRole("tab", { name: /Result/ }).click();
      await expect(page.getByText(sentence)).toBeVisible();
      expect((await new AxeBuilder({ page }).analyze()).violations).toEqual([]);
      expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
    }
  });
}
