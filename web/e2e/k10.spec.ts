import AxeBuilder from "@axe-core/playwright";
import { expect, test } from "@playwright/test";

for (const colorScheme of ["light", "dark"] as const) {
  for (const width of [360, 1440]) {
    test(`K10 delivery states are accessible at ${width}px in ${colorScheme}`, async ({ page }) => {
      await page.setViewportSize({ width, height: 900 });
      await page.emulateMedia({ colorScheme });
      for (const [key, sentence] of [
        ["REQ-078", "Approved and waiting for GitHub to merge."],
        ["REQ-079", "YuCrew is merging this pull request on GitHub."],
      ] as const) {
        await page.goto(`/runs/${key}`);
        await page.getByRole("tab", { name: /Result/ }).click();
        const card = page.getByRole("heading", { name: "Delivery", exact: true }).locator("..");
        await expect(card.getByText(sentence)).toBeVisible();
        if (key === "REQ-078") await expect(card.getByText(/approval still counts/)).toBeVisible();
        expect((await new AxeBuilder({ page }).analyze()).violations).toEqual([]);
        expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
      }
      await page.goto("/approvals/AP-PR-1");
      await expect(page.getByRole("heading", { name: "Merge", exact: true })).toBeVisible();
      await expect(page.getByText("No merge is waiting.")).toBeVisible();
      expect((await new AxeBuilder({ page }).analyze()).violations).toEqual([]);
      expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
    });
  }
}
